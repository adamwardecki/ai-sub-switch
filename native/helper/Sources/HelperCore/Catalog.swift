import Foundation

public struct CodexTarget: Equatable {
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

public struct CodexCatalog {
    let harnessLabel: String
    let effortLabels: [String: String]
    let models: [String: (label: String, effort: String)]

    public init(data: Data) throws {
        var value: Any = try JSONSerialization.jsonObject(with: data, options: .fragmentsAllowed)
        if let outer = value as? [String: Any], let inner = outer["catalog"] { value = inner }
        for _ in 0..<3 {
            guard let text = value as? String else { break }
            value = try JSONSerialization.jsonObject(with: Data(text.utf8), options: .fragmentsAllowed)
        }
        guard let root = value as? [String: Any],
              let catalog = root["catalog"] as? [String: Any],
              let harnesses = catalog["harnesses"] as? [String: Any],
              let codex = harnesses["codex"] as? [String: Any],
              let label = codex["label"] as? String, !label.isEmpty,
              let config = (codex["configs"] as? [[String: Any]])?.first,
              let rows = config["models"] as? [[String: Any]]
        else { throw HelperError.refused("Conductor's model catalog could not be read") }
        harnessLabel = label
        effortLabels = codex["effortLevelLabels"] as? [String: String] ?? [:]
        var models: [String: (label: String, effort: String)] = [:]
        for row in rows where row["status"] as? String == "picker" {
            guard let id = row["id"] as? String, let name = row["label"] as? String,
                  let effort = row["defaultEffortLevel"] as? String
            else { throw HelperError.refused("Conductor's model catalog has an invalid model") }
            models[id] = (name, effort)
        }
        self.models = models
    }

    /// The effort is always the model's catalog default: the helper does not
    /// change effort in Conductor's UI, it only verifies it afterwards.
    public func target(model: String, effort: String) throws -> CodexTarget {
        guard let entry = models[model], entry.effort == effort
        else { throw HelperError.refused("Codex model is not in Conductor's picker") }
        return CodexTarget(
            model: model, effort: effort, searchText: entry.label,
            pickerLabel: "\(entry.label) \(harnessLabel)",
            composerLabel: "Change agent (\(entry.label) · \(effortLabels[effort] ?? effort))"
        )
    }
}
