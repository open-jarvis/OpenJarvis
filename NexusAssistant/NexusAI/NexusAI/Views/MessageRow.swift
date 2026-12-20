import SwiftUI
import UIKit

struct MessageRow: View {
    let message: Message
    let canRegenerate: Bool
    let onRegenerate: () -> Void
    let onDelete: () -> Void

    @Environment(\.palette) private var palette

    var body: some View {
        Group {
            if message.role == .user {
                userBubble
            } else {
                assistantBody
            }
        }
        .contextMenu {
            Button {
                UIPasteboard.general.string = message.content
            } label: {
                Label("Copy", systemImage: "doc.on.doc")
            }
            ShareLink(item: message.content)
            if canRegenerate {
                Button(action: onRegenerate) {
                    Label("Regenerate", systemImage: "arrow.clockwise")
                }
            }
            Divider()
            Button(role: .destructive, action: onDelete) {
                Label("Delete", systemImage: "trash")
            }
        }
    }

    private var userBubble: some View {
        HStack {
            Spacer(minLength: 48)
            VStack(alignment: .trailing, spacing: 8) {
                if !message.imageData.isEmpty {
                    ImageStrip(images: message.imageData)
                }
                if !message.content.isEmpty {
                    Text(message.content)
                        .font(.body)
                        .foregroundStyle(palette.text)
                        .textSelection(.enabled)
                        .padding(.horizontal, 14)
                        .padding(.vertical, 10)
                        .background(palette.surface0, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                }
            }
        }
    }

    private var assistantBody: some View {
        HStack(alignment: .top, spacing: 10) {
            AssistantAvatar(isError: message.isError)
            VStack(alignment: .leading, spacing: 8) {
                if !message.toolActivity.isEmpty {
                    ToolActivityChips(activities: message.toolActivity)
                }
                if message.isError {
                    Text(message.content)
                        .font(.callout)
                        .foregroundStyle(palette.red)
                } else {
                    MarkdownText(message.content)
                }
                if canRegenerate {
                    HStack(spacing: 16) {
                        CopyButton(text: message.content)
                        Button(action: onRegenerate) {
                            Image(systemName: "arrow.clockwise")
                        }
                        .accessibilityLabel("Regenerate")
                    }
                    .font(.footnote)
                    .foregroundStyle(palette.overlay1)
                    .padding(.top, 2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct StreamingRow: View {
    let text: String

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            AssistantAvatar(isError: false, isThinking: true)
            Group {
                if text.isEmpty {
                    TypingIndicator()
                        .padding(.top, 8)
                } else {
                    MarkdownText(text)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct AssistantAvatar: View {
    let isError: Bool
    var isThinking = false
    @Environment(\.palette) private var palette

    var body: some View {
        Image(systemName: isError ? "exclamationmark" : "sparkle")
            .font(.system(size: 13, weight: .bold))
            .foregroundStyle(palette.crust)
            .frame(width: 26, height: 26)
            .background(isError ? palette.red : palette.peach, in: Circle())
            .symbolEffect(.pulse, isActive: isThinking)
            .accessibilityHidden(true)
    }
}

private struct TypingIndicator: View {
    @Environment(\.palette) private var palette

    var body: some View {
        TimelineView(.animation) { context in
            let t = context.date.timeIntervalSinceReferenceDate
            HStack(spacing: 5) {
                ForEach(0..<3) { index in
                    Circle()
                        .fill(palette.overlay2)
                        .frame(width: 7, height: 7)
                        .opacity(0.35 + 0.65 * max(0, sin((t * 4) - Double(index) * 0.7)))
                }
            }
        }
        .accessibilityLabel("Thinking")
    }
}

struct CopyButton: View {
    let text: String
    @State private var copied = false

    var body: some View {
        Button {
            UIPasteboard.general.string = text
            copied = true
            Task {
                try? await Task.sleep(for: .seconds(1.5))
                copied = false
            }
        } label: {
            Image(systemName: copied ? "checkmark" : "doc.on.doc")
                .contentTransition(.symbolEffect(.replace))
        }
        .accessibilityLabel(copied ? "Copied" : "Copy")
    }
}

struct ImageStrip: View {
    let images: [Data]

    var body: some View {
        HStack(spacing: 6) {
            ForEach(Array(images.enumerated()), id: \.offset) { _, data in
                if let image = UIImage(data: data) {
                    Image(uiImage: image)
                        .resizable()
                        .scaledToFill()
                        .frame(width: 96, height: 96)
                        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
                }
            }
        }
    }
}

struct ToolActivityChips: View {
    let activities: [String]
    @Environment(\.palette) private var palette

    var body: some View {
        FlowLayout(spacing: 6) {
            ForEach(Array(activities.enumerated()), id: \.offset) { _, activity in
                HStack(spacing: 4) {
                    Image(systemName: icon(for: activity))
                        .font(.caption2)
                    Text(activity)
                        .font(.caption2)
                        .lineLimit(1)
                }
                .foregroundStyle(palette.subtext0)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(palette.surface0, in: Capsule())
            }
        }
    }

    private func icon(for activity: String) -> String {
        let lower = activity.lowercased()
        if lower.contains("task") || lower.contains("reminder") { return "checklist" }
        if lower.contains("memor") || lower.contains("remember") || lower.contains("forgot") { return "brain" }
        return "wrench.and.screwdriver"
    }
}

private struct FlowLayout: Layout {
    var spacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let result = arrange(proposal: proposal, subviews: subviews)
        return result.size
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let result = arrange(proposal: proposal, subviews: subviews)
        for (index, frame) in result.frames.enumerated() {
            subviews[index].place(at: CGPoint(x: bounds.minX + frame.minX, y: bounds.minY + frame.minY), proposal: .unspecified)
        }
    }

    private func arrange(proposal: ProposedViewSize, subviews: Subviews) -> (size: CGSize, frames: [CGRect]) {
        let maxWidth = proposal.width ?? .infinity
        var frames: [CGRect] = []
        var x: CGFloat = 0
        var y: CGFloat = 0
        var rowHeight: CGFloat = 0

        for subview in subviews {
            let size = subview.sizeThatFits(.unspecified)
            if x + size.width > maxWidth, x > 0 {
                x = 0
                y += rowHeight + spacing
                rowHeight = 0
            }
            frames.append(CGRect(x: x, y: y, width: size.width, height: size.height))
            rowHeight = max(rowHeight, size.height)
            x += size.width + spacing
        }

        return (CGSize(width: maxWidth, height: y + rowHeight), frames)
    }
}
