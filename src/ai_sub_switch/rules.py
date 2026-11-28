from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from subprocess import SubprocessError

from .contracts import Candidate, HostAdapter, ProviderBackend
from .domain import Account, Availability, BlockedTurn, Config, ModelChoice, Selection

FRESHNESS = timedelta(seconds=60)
# cswap 1.2.0 polls no faster than every three minutes and normally treats
# readings up to five minutes old as usable for switch decisions.
CLAUDE_FRESHNESS = timedelta(minutes=5)


def _mapped_model(
    source: ModelChoice, account: Account, config: Config
) -> ModelChoice | None:
    matches = [
        mapping
        for mapping in config.mappings
        if mapping.source_provider == source.provider
        and mapping.source_model == source.model
        and mapping.destination_provider == account.provider
    ]
    for scope in (account.id, None):
        for mapping in matches:
            if mapping.destination_account == scope:
                return mapping.target
    return source if source.provider == account.provider else None


def select_target(
    turn: BlockedTurn,
    config: Config,
    availability: Mapping[str, Availability],
    now: datetime,
) -> Selection:
    accounts = {account.id: account for account in config.accounts}
    source = accounts.get(turn.account_id) if turn.account_id else None
    if source is None or source.provider != turn.source.provider:
        return Selection("attention", None, None, None, "Source account is unknown")

    def fresh_status(account: Account) -> Availability | None:
        status = availability.get(account.id)
        freshness = CLAUDE_FRESHNESS if account.provider == "claude" else FRESHNESS
        if (
            status is not None
            and status.account_id == account.id
            and timedelta(0) <= now - status.observed_at <= freshness
        ):
            return status
        return None

    original = fresh_status(source)
    if (
        source.enabled
        and original
        and original.state == "ready"
        and original.observed_at > turn.observed_at
    ):
        return Selection(
            "resume", source.id, turn.source, None, "Original account recovered"
        )

    retry_times = []
    needs_login = False
    for account in (
        source,
        *(accounts[key] for key in config.order if key != source.id),
    ):
        if not account.enabled:
            continue
        status = fresh_status(account)
        if account.id == source.id and (
            status is None or status.observed_at <= turn.observed_at
        ):
            if turn.resets_at and turn.resets_at > now:
                retry_times.append(turn.resets_at)
                continue
            status = None
        if status is None or status.state == "unknown":
            retry_times.append(now + FRESHNESS)
        elif status.state == "exhausted":
            reset = status.resets_at
            retry_times.append(reset if reset and reset > now else now + FRESHNESS)
        elif status.state == "reauth":
            needs_login = True
        else:
            model = _mapped_model(turn.source, account, config)
            if model is None:
                return Selection(
                    "attention", account.id, None, None, "No destination model mapping"
                )
            return Selection(
                "handoff", account.id, model, None, "Next available account"
            )

    if retry_times:
        return Selection("wait", None, None, min(retry_times), "Waiting for capacity")
    reason = "Account sign-in required" if needs_login else "No enabled account"
    return Selection("attention", None, None, None, reason)


def _candidate(
    turn: BlockedTurn,
    account: Account,
    config: Config,
    host: HostAdapter,
    providers: Mapping[str, ProviderBackend],
    clock: Callable[[], datetime],
) -> tuple[Candidate | None, str]:
    backend = providers.get(account.provider)
    if not account.enabled or backend is None:
        return None, "Account or provider unavailable"
    original = account.id == turn.account_id
    model = turn.source if original else _mapped_model(turn.source, account, config)
    if model is None or model.provider != account.provider:
        return None, "No destination model mapping"
    retry = model == turn.source
    features = host.capabilities(turn)
    if not (features.same_chat_retry if retry else features.transcript_handoff):
        return None, "Host does not support this recovery action"
    if (
        model.provider != turn.source.provider
        and model.provider not in config.handoff_consent
    ):
        return None, "Transcript transfer requires consent"
    if retry and not original and not backend.can_activate(account):
        return None, "Provider cannot activate this account"
    binding = host.binding(account)
    if (
        binding is None
        or binding.provider != account.provider
        or binding.account_id != account.id
        or not binding.executable.is_absolute()
        or not binding.scope_id
        or not binding.profile
        or binding.verified_at > clock()
    ):
        return None, "Destination login is unverified"
    candidate = Candidate(
        account, model, binding, "retry" if retry else "continue_new_chat"
    )
    if (
        not backend.can_activate(account)
        and backend.active(binding.scope_id) != account.id
    ):
        return None, "Destination login is not active"
    if not host.supports(turn, candidate):
        return None, "Host does not support the destination model or account"
    status = backend.usage(account, binding)
    if (
        status.account_id != account.id
        or not timedelta(0)
        <= clock() - status.observed_at
        <= backend.fresh_for(account)
        or (original and status.observed_at <= turn.observed_at)
        or status.state == "unknown"
    ):
        return None, "Waiting for fresh capacity"
    if status.state != "ready":
        return (
            None,
            "Account sign-in required"
            if status.state == "reauth"
            else "Waiting for capacity",
        )
    return candidate, ""


def eligible_candidates(
    turn: BlockedTurn,
    config: Config,
    host: HostAdapter,
    providers: Mapping[str, ProviderBackend],
    now: datetime,
    *,
    rejections: dict[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[Candidate, ...]:
    """Filter before ranking so an unsupported destination cannot hide a later fallback."""
    status = host.detect()
    accounts = {account.id: account for account in config.accounts}
    source = accounts.get(turn.account_id) if turn.account_id else None
    if (
        not status.installed
        or not status.compatible
        or source is None
        or source.provider != turn.source.provider
    ):
        return ()
    read_time = clock if clock is not None else lambda: now
    eligible = []
    for account_id in dict.fromkeys((source.id, *config.order)):
        account = accounts.get(account_id)
        if account is None:
            continue
        try:
            result, reason = _candidate(
                turn, account, config, host, providers, read_time
            )
        except (OSError, ValueError, RuntimeError, SubprocessError):
            result, reason = None, "Could not verify destination capacity or login"
        if result is not None:
            eligible.append(result)
        elif rejections is not None:
            rejections[account_id] = reason
    return tuple(eligible)


def select_recovery(
    turn: BlockedTurn, candidates: tuple[Candidate, ...]
) -> Candidate | None:
    if not candidates:
        return None
    return next(
        (item for item in candidates if item.account.id == turn.account_id),
        candidates[0],
    )
