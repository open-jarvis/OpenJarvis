import Foundation
import SwiftData

@Model
final class CareEvent {
    var id: UUID = UUID()
    var typeRaw: String = CareType.water.rawValue
    var at: Date = Date()
    var source: String = "nexus"

    var type: CareType {
        get { CareType(rawValue: typeRaw) ?? .water }
        set { typeRaw = newValue.rawValue }
    }

    init(type: CareType, at: Date = Date(), source: String = "nexus") {
        self.typeRaw = type.rawValue
        self.at = at
        self.source = source
    }
}