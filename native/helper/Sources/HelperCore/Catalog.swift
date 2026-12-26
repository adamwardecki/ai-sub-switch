import Foundation

public struct HarnessTarget: Equatable {
    public let harness: String
    public let model: String
    public let effort: String
    public let searchText: String
    public let pickerLabel: String
    public let composerLabel: String

    public func matchesPickerOption(role: String, title: String) -> Bool {
        let name = title.split(whereSeparator: \.isWhitespace).joined(separator: " ")
        return role == "AXMenuItem" && (name == pickerLabel || name == pickerLabel + " Opens in new chat")
    }
}

/// The version of a Conductor-managed agent binary, read from its resolved
/// path: it must be exactly `<data>/agent-binaries/<name>/<version>/<name>`
/// with a plain numeric version. The caller resolves symlinks; nil means refuse.
public func managedVersion(resolved: URL, data: URL, name: String) -> String? {
    let binary = resolved.standardizedFileURL.pathComponents
    let root = data.standardizedFileURL.pathComponents
    guard binary.count == root.count + 4, Array(binary.prefix(root.count)) == root else { return nil }
    let tail = Array(binary.suffix(4))
    guard tail[0] == "agent-binaries", tail[1] == name, tail[3] == name,
          HarnessCatalog.version(tail[2]) != nil
    else { return nil }
    return tail[2]
}

/// Conductor's cached model catalog for one harness, with the same rules as
/// the engine's `catalog.py`: only picker rows, a picker row with no effort
/// levels and no default is skipped, and with several configs the newest one
/// the installed harness version satisfies applies.
public struct HarnessCatalog {
    let harness: String
    let harnessLabel: String
    let effortLabels: [String: String]
    let models: [String: (label: String, effort: String)]

    /// Numeric version parts; nil unless every part is a plain non-negative number.
    static func version(_ text: String) -> [Int]? {
        let parts = text.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.allSatisfy({ !$0.isEmpty && $0.allSatisfy { ("0"..."9").contains($0) } }) else { return nil }
        let numbers = parts.compactMap { Int($0) }
        return numbers.count == parts.count ? numbers : nil
    }

    public init(data: Data, harness: String, version: String?) throws {
        var value: Any = try JSONSerialization.jsonObject(with: data, options: .fragmentsAllowed)
        if let outer = value as? [String: Any], let inner = outer["catalog"] { value = inner }
        for _ in 0..<3 {
            guard let text = value as? String else { break }
            value = try JSONSerialization.jsonObject(with: Data(text.utf8), options: .fragmentsAllowed)
        }
        guard let root = value as? [String: Any],
              let catalog = root["catalog"] as? [String: Any],
              let harnesses = catalog["harnesses"] as? [String: Any],
              let entry = harnesses[harness] as? [String: Any],
              let label = entry["label"] as? String, !label.isEmpty,
              let configs = entry["configs"] as? [[String: Any]], !configs.isEmpty
        else { throw HelperError.refused("Conductor's model catalog could not be read") }
        let config: [String: Any]
        if configs.count == 1 {
            config = configs[0]  // A single config is used whatever the version.
        } else {
            guard let version else { throw HelperError.refused("The installed harness version is unknown") }
            guard let installed = Self.version(version)
            else { throw HelperError.refused("The installed harness version is not understood") }
            let minimums = try configs.map { item -> [Int] in
                guard let minimum = (item["minHarnessVersion"] as? String).flatMap(Self.version)
                else { throw HelperError.refused("Conductor's model catalog has an invalid version") }
                return minimum
            }
            // `[Int]` compares element by element, so 2.1.1000 is above 2.1.332.
            let usable = zip(minimums, configs).filter { !installed.lexicographicallyPrecedes($0.0) }
            guard let best = usable.max(by: { $0.0.lexicographicallyPrecedes($1.0) }) else {
                throw HelperError.refused("No model catalog config applies to the installed harness")
            }
            config = best.1
        }
        guard let rows = config["models"] as? [[String: Any]]
        else { throw HelperError.refused("Conductor's model catalog could not be read") }
        self.harness = harness
        harnessLabel = label
        effortLabels = entry["effortLevelLabels"] as? [String: String] ?? [:]
        var models: [String: (label: String, effort: String)] = [:]
        for row in rows where row["status"] as? String == "picker" {
            let levels = row["effortLevels"]
            // No effort to verify in Conductor: never a handoff target.
            if (levels as? [Any])?.isEmpty == true && row["defaultEffortLevel"] == nil { continue }
            guard let id = row["id"] as? String, !id.isEmpty,
                  let name = row["label"] as? String, !name.isEmpty,
                  let efforts = levels as? [String],
                  let effort = row["defaultEffortLevel"] as? String, !effort.isEmpty,
                  efforts.contains(effort)
            else { throw HelperError.refused("Conductor's model catalog has an invalid model") }
            models[id] = (name, effort)
        }
        self.models = models
    }

    /// The effort is always the model's catalog default: the helper does not
    /// change effort in Conductor's UI, it only verifies it afterwards.
    public func target(model: String, effort: String) throws -> HarnessTarget {
        guard let entry = models[model]
        else { throw HelperError.refused("\(model) is not in Conductor's picker") }
        guard entry.effort == effort
        else { throw HelperError.refused("\(model) has no \(effort) default in Conductor's picker") }
        return HarnessTarget(
            harness: harness, model: model, effort: effort, searchText: entry.label,
            pickerLabel: "\(entry.label) \(harnessLabel)",
            composerLabel: "Change agent (\(entry.label) · \(effortLabels[effort] ?? effort))"
        )
    }
}
