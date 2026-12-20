import SwiftUI
import SwiftData

struct ConversationListView: View {
    @Binding var selection: Conversation?
    let onNewChat: () -> Void
    let onOpenTasks: () -> Void
    let onOpenMemory: () -> Void
    let onOpenToday: () -> Void

    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var context
    @Query(sort: \Conversation.updatedAt, order: .reverse) private var conversations: [Conversation]
    @Query(filter: #Predicate<TaskItem> { !$0.isCompleted }) private var openTasks: [TaskItem]

    private var openTaskCount: Int? { openTasks.isEmpty ? nil : openTasks.count }

    @State private var searchText = ""
    @State private var showSettings = false
    @State private var renaming: Conversation?
    @State private var renameText = ""

    var body: some View {
        List(selection: $selection) {
            if searchText.isEmpty {
                Section {
                    shortcutRow("Tasks", systemImage: "checklist", color: palette.green, badge: openTaskCount, action: onOpenTasks)
                    shortcutRow("Memory", systemImage: "brain", color: palette.mauve, badge: nil, action: onOpenMemory)
                    shortcutRow("Today", systemImage: "sun.max.fill", color: palette.peach, badge: nil, action: onOpenToday)
                }
            }
            ForEach(sections, id: \.title) { section in
                Section {
                    ForEach(section.items) { conversation in
                        row(conversation)
                    }
                } header: {
                    Text(section.title)
                        .font(.footnote.weight(.semibold))
                        .foregroundStyle(palette.overlay1)
                }
            }
        }
        .listStyle(.sidebar)
        .scrollContentBackground(.hidden)
        .background(palette.mantle)
        .overlay {
            if conversations.isEmpty {
                ContentUnavailableView("No chats yet", systemImage: "bubble.left.and.bubble.right", description: Text("Start a conversation with your local AI."))
                    .foregroundStyle(palette.subtext0)
            } else if sections.isEmpty {
                ContentUnavailableView.search(text: searchText)
            }
        }
        .searchable(text: $searchText, prompt: "Search chats")
        .navigationTitle("Nexus")
        .toolbar {
            ToolbarItem(placement: .topBarLeading) {
                Button { showSettings = true } label: {
                    Image(systemName: "gearshape")
                }
                .accessibilityLabel("Settings")
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button(action: onNewChat) {
                    Image(systemName: "square.and.pencil")
                }
                .accessibilityLabel("New chat")
            }
        }
        .sheet(isPresented: $showSettings) {
            SettingsView()
        }
        .alert("Rename chat", isPresented: Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })) {
            TextField("Title", text: $renameText)
            Button("Save") {
                let title = renameText.trimmingCharacters(in: .whitespacesAndNewlines)
                if let renaming, !title.isEmpty {
                    renaming.title = title
                    try? context.save()
                }
                renaming = nil
            }
            Button("Cancel", role: .cancel) { renaming = nil }
        }
    }

    private func row(_ conversation: Conversation) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack(spacing: 6) {
                if conversation.isPinned {
                    Image(systemName: "pin.fill")
                        .font(.caption2)
                        .foregroundStyle(palette.peach)
                }
                Text(conversation.title)
                    .font(.body)
                    .foregroundStyle(palette.text)
                    .lineLimit(1)
            }
            Text(conversation.model)
                .font(.caption)
                .foregroundStyle(palette.overlay1)
                .lineLimit(1)
        }
        .padding(.vertical, 2)
        .tag(conversation)
        .listRowBackground(selection?.id == conversation.id ? palette.surface0 : palette.mantle)
        .swipeActions(edge: .trailing) {
            Button(role: .destructive) { delete(conversation) } label: {
                Label("Delete", systemImage: "trash")
            }
        }
        .swipeActions(edge: .leading) {
            Button { togglePin(conversation) } label: {
                Label(conversation.isPinned ? "Unpin" : "Pin", systemImage: conversation.isPinned ? "pin.slash" : "pin")
            }
            .tint(palette.peach)
        }
        .contextMenu {
            Button { renameText = conversation.title; renaming = conversation } label: {
                Label("Rename", systemImage: "pencil")
            }
            Button { togglePin(conversation) } label: {
                Label(conversation.isPinned ? "Unpin" : "Pin", systemImage: conversation.isPinned ? "pin.slash" : "pin")
            }
            Divider()
            Button(role: .destructive) { delete(conversation) } label: {
                Label("Delete", systemImage: "trash")
            }
        }
    }

    private func shortcutRow(_ title: String, systemImage: String, color: Color, badge: Int?, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 12) {
                Image(systemName: systemImage)
                    .font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(color)
                    .frame(width: 28, height: 28)
                    .background(color.opacity(0.15), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                Text(title)
                    .foregroundStyle(palette.text)
                Spacer()
                if let badge {
                    Text("\(badge)")
                        .font(.caption.weight(.semibold).monospacedDigit())
                        .foregroundStyle(palette.subtext0)
                }
            }
        }
        .listRowBackground(palette.mantle)
    }

    private func togglePin(_ conversation: Conversation) {
        conversation.isPinned.toggle()
        try? context.save()
    }

    private func delete(_ conversation: Conversation) {
        let wasSelected = selection?.id == conversation.id
        context.delete(conversation)
        try? context.save()
        if wasSelected { onNewChat() }
    }

    // MARK: - Grouping

    private struct ConversationSection {
        let title: String
        let items: [Conversation]
    }

    private var sections: [ConversationSection] {
        let query = searchText.trimmingCharacters(in: .whitespaces)
        let filtered = query.isEmpty ? conversations : conversations.filter { conversation in
            conversation.title.localizedCaseInsensitiveContains(query)
                || conversation.messages.contains { $0.content.localizedCaseInsensitiveContains(query) }
        }

        let calendar = Calendar.current
        let startOfToday = calendar.startOfDay(for: .now)
        let startOfYesterday = calendar.date(byAdding: .day, value: -1, to: startOfToday)!
        let startOfWeek = calendar.date(byAdding: .day, value: -7, to: startOfToday)!

        var buckets: [(String, [Conversation])] = [
            ("Pinned", []), ("Today", []), ("Yesterday", []), ("Previous 7 Days", []), ("Older", []),
        ]
        for conversation in filtered {
            let index: Int
            if conversation.isPinned { index = 0 }
            else if conversation.updatedAt >= startOfToday { index = 1 }
            else if conversation.updatedAt >= startOfYesterday { index = 2 }
            else if conversation.updatedAt >= startOfWeek { index = 3 }
            else { index = 4 }
            buckets[index].1.append(conversation)
        }
        return buckets.filter { !$0.1.isEmpty }.map { ConversationSection(title: $0.0, items: $0.1) }
    }
}
