import SwiftUI
import SwiftData

struct MemoryView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(\.modelContext) private var modelContext
    @Query(sort: \MemoryItem.createdAt) private var memories: [MemoryItem]

    @State private var newMemory = ""
    @FocusState private var isFieldFocused: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                inputBar

                if memories.isEmpty {
                    emptyState
                } else {
                    List {
                        ForEach(memories) { item in
                            MemoryRow(item: item)
                                .listRowBackground(palette.mantle)
                        }
                        .onDelete(perform: delete)
                    }
                    .listStyle(.insetGrouped)
                }
            }
            .background(palette.base)
            .scrollContentBackground(.hidden)
            .navigationTitle("Memory")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }

    private var inputBar: some View {
        HStack(spacing: 8) {
            TextField("Add a memory…", text: $newMemory, axis: .vertical)
                .lineLimit(1...3)
                .focused($isFieldFocused)
                .foregroundStyle(palette.text)
            Button {
                addMemory()
            } label: {
                Image(systemName: "plus.circle.fill")
                    .font(.title2)
                    .foregroundStyle(palette.mauve)
            }
            .disabled(newMemory.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
        }
        .padding()
        .background(palette.mantle)
    }

    private var emptyState: some View {
        VStack(spacing: 12) {
            Spacer()
            Image(systemName: "brain")
                .font(.system(size: 40))
                .foregroundStyle(palette.overlay1)
            Text("No memories yet")
                .font(.headline)
                .foregroundStyle(palette.text)
            Text("Nexus adds these to every conversation.")
                .font(.subheadline)
                .foregroundStyle(palette.subtext0)
                .multilineTextAlignment(.center)
                .padding(.horizontal, 32)
            Spacer()
        }
    }

    private func addMemory() {
        let content = newMemory.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !content.isEmpty else { return }
        modelContext.insert(MemoryItem(content: content))
        try? modelContext.save()
        newMemory = ""
    }

    private func delete(at offsets: IndexSet) {
        for index in offsets {
            modelContext.delete(memories[index])
        }
        try? modelContext.save()
    }
}

// MARK: - Memory Row

private struct MemoryRow: View {
    @Environment(\.palette) private var palette
    @Bindable var item: MemoryItem

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            TextField("Memory", text: $item.content, axis: .vertical)
                .lineLimit(1...5)
                .foregroundStyle(palette.text)
                .textFieldStyle(.plain)
            Text(item.createdAt, style: .date)
                .font(.caption2)
                .foregroundStyle(palette.overlay2)
        }
        .padding(.vertical, 4)
    }
}