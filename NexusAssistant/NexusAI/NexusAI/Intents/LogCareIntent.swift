import AppIntents
import SwiftData

enum CareKindAppEnum: String, AppEnum {
    case water, food, bathroom, `break`, meds

    static var typeDisplayRepresentation = TypeDisplayRepresentation(name: "Care type")

    static var caseDisplayRepresentations: [CareKindAppEnum: DisplayRepresentation] {
        [
            .water: "Water",
            .food: "Food",
            .bathroom: "Bathroom",
            .break: "Break",
            .meds: "Meds",
        ]
    }

    var careType: CareType {
        CareType(rawValue: rawValue) ?? .water
    }
}

struct LogCareIntent: AppIntent {
    static var title: LocalizedStringResource = "Log Care"
    static var description = IntentDescription("Log water, food, a break, bathroom, or meds in Nexus.")
    static var openAppWhenRun = false

    @Parameter(title: "Type")
    var type: CareKindAppEnum

    @MainActor
    func perform() async throws -> some IntentResult {
        let context = AppModelContainer.shared.mainContext
        CareService.log(type: type.careType, context: context)
        return .result(dialog: IntentDialog(stringLiteral: "Logged \(type.careType.label.lowercased())."))
    }
}