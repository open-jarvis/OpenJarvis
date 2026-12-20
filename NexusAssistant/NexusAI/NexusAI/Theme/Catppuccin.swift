import SwiftUI

enum CatppuccinFlavor: String, CaseIterable, Identifiable, Codable {
    case mocha, macchiato, frappe

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .mocha: "Mocha"
        case .macchiato: "Macchiato"
        case .frappe: "Frappé"
        }
    }

    var palette: Palette {
        switch self {
        case .mocha: .mocha
        case .macchiato: .macchiato
        case .frappe: .frappe
        }
    }
}

struct Palette: Equatable {
    let rosewater, flamingo, pink, mauve, red, maroon, peach, yellow, green, teal, sky, sapphire, blue, lavender: Color
    let text, subtext1, subtext0, overlay2, overlay1, overlay0, surface2, surface1, surface0, base, mantle, crust: Color

    var accent: Color { mauve }

    private init(_ hex: [UInt32]) {
        let c = hex.map(Color.init(hex:))
        (rosewater, flamingo, pink, mauve, red, maroon, peach) = (c[0], c[1], c[2], c[3], c[4], c[5], c[6])
        (yellow, green, teal, sky, sapphire, blue, lavender) = (c[7], c[8], c[9], c[10], c[11], c[12], c[13])
        (text, subtext1, subtext0, overlay2, overlay1, overlay0) = (c[14], c[15], c[16], c[17], c[18], c[19])
        (surface2, surface1, surface0, base, mantle, crust) = (c[20], c[21], c[22], c[23], c[24], c[25])
    }

    // Official values from https://catppuccin.com/palette
    static let mocha = Palette([
        0xf5e0dc, 0xf2cdcd, 0xf5c2e7, 0xcba6f7, 0xf38ba8, 0xeba0ac, 0xfab387,
        0xf9e2af, 0xa6e3a1, 0x94e2d5, 0x89dceb, 0x74c7ec, 0x89b4fa, 0xb4befe,
        0xcdd6f4, 0xbac2de, 0xa6adc8, 0x9399b2, 0x7f849c, 0x6c7086,
        0x585b70, 0x45475a, 0x313244, 0x1e1e2e, 0x181825, 0x11111b,
    ])

    static let macchiato = Palette([
        0xf4dbd6, 0xf0c6c6, 0xf5bde6, 0xc6a0f6, 0xed8796, 0xee99a0, 0xf5a97f,
        0xeed49f, 0xa6da95, 0x8bd5ca, 0x91d7e3, 0x7dc4e4, 0x8aadf4, 0xb7bdf8,
        0xcad3f5, 0xb8c0e0, 0xa5adcb, 0x939ab7, 0x8087a2, 0x6e738d,
        0x5b6078, 0x494d64, 0x363a4f, 0x24273a, 0x1e2030, 0x181926,
    ])

    static let frappe = Palette([
        0xf2d5cf, 0xeebebe, 0xf4b8e4, 0xca9ee6, 0xe78284, 0xea999c, 0xef9f76,
        0xe5c890, 0xa6d189, 0x81c8be, 0x99d1db, 0x85c1dc, 0x8caaee, 0xbabbf1,
        0xc6d0f5, 0xb5bfe2, 0xa5adce, 0x949cbb, 0x838ba7, 0x737994,
        0x626880, 0x51576d, 0x414559, 0x303446, 0x292c3c, 0x232634,
    ])
}

nonisolated extension Color {
    init(hex: UInt32) {
        self.init(
            .sRGB,
            red: Double((hex >> 16) & 0xff) / 255,
            green: Double((hex >> 8) & 0xff) / 255,
            blue: Double(hex & 0xff) / 255
        )
    }
}

extension EnvironmentValues {
    @Entry var palette: Palette = CatppuccinFlavor.mocha.palette
}
