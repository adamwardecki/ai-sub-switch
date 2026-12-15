// Print role|title for the front Conductor window. Dev tool; needs Accessibility.
// Usage: swift scripts/ax-dump.swift > /tmp/ax.txt
import AppKit
import ApplicationServices

guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: "com.conductor.app").first
else { fatalError("Conductor is not running") }
guard AXIsProcessTrusted() else { fatalError("Allow Accessibility for this terminal") }

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var value: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success ? value : nil
}

func title(_ element: AXUIElement) -> String {
    for key in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute] {
        if let text = attribute(element, key as String) as? String, !text.isEmpty { return text }
    }
    return ""
}

let roles: Set<String> = ["AXStaticText", "AXButton", "AXPopUpButton", "AXMenuItem", "AXTextField", "AXTextArea"]
var stack = [AXUIElementCreateApplication(app.processIdentifier)]
var visited = 0
while let element = stack.popLast(), visited < 50_000 {
    visited += 1
    let role = attribute(element, kAXRoleAttribute as String) as? String ?? ""
    if roles.contains(role) {
        print("\(role)|\(title(element).replacingOccurrences(of: "\n", with: " ").prefix(200))")
    }
    if let children = attribute(element, kAXChildrenAttribute as String) as? [AXUIElement] {
        stack.append(contentsOf: children.reversed())
    }
}
