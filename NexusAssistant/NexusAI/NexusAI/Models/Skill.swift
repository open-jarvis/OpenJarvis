import Foundation
import SwiftData

/// A reusable set of instructions the assistant can load on demand, like a Claude skill (SKILL.md).
@Model
final class Skill {
    var id: UUID = UUID()
    /// Short identifier the model uses with `use_skill`, e.g. "price-hunter".
    var name: String = ""
    /// One line telling the model when to use this skill.
    var summary: String = ""
    /// Full Markdown instructions returned when the skill is loaded.
    var instructions: String = ""
    var isEnabled: Bool = true
    var isBuiltIn: Bool = false
    var createdAt: Date = Date()

    init(name: String, summary: String, instructions: String, isBuiltIn: Bool = false) {
        self.name = name
        self.summary = summary
        self.instructions = instructions
        self.isBuiltIn = isBuiltIn
    }
}
