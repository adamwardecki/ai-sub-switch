from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from subprocess import SubprocessError

from .contracts import Candidate, HostAdapter, ProviderBackend
from .domain import Account, BlockedTurn, Config, ModelChoice

# cswap 1.2.0 polls no faster than every three minutes and normally treats
# readings up to five minutes old as usable for switch decisions.
CLAUDE_FRESHNESS = timedelta(minutes=5)


def _mapped_model(
    source: ModelChoice, account: Account, config: Config
) -> ModelChoice | None:
    for model in (source.model, "*"):
        matches = [
            mapping
            for mapping in config.mappings
            if mapping.source_provider == source.provider
            and mapping.source_model == model
            and mapping.destination_provider == account.provider
        ]
        for scope in (account.id, None):
            for mapping in matches:
                if mapping.destination_account == scope:
                    return mapping.target
    return source if source.provider == account.provider else None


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
    if model.provider != turn.source.provider and not config.handoff:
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
    retry_possible = host.capabilities(turn).same_chat_retry
    for account_id in dict.fromkeys((source.id, *config.order)):
        account = accounts.get(account_id)
        if account is None or (
            account.id == source.id
            and source.provider != "claude"
            and not retry_possible
        ):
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
    if source.provider != "claude":
        # A cross-provider (Codex) source cannot retry in place: prefer a
        # destination whose login is already active, so no shared login has to
        # switch. An unreadable login counts as needing a switch.
        seen: dict[tuple[str, str], str | None] = {}

        def switch_needed(candidate):
            key = (candidate.account.provider, candidate.binding.scope_id)
            if key not in seen:
                try:
                    seen[key] = providers[key[0]].active(key[1])
                except (OSError, ValueError, RuntimeError, SubprocessError):
                    seen[key] = None
            return seen[key] != candidate.account.id

        eligible.sort(key=switch_needed)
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
