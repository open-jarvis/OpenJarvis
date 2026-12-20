import SwiftUI
import SwiftData
import UIKit

struct TasksView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette
    @Environment(AppSettings.self) private var settings
    @Environment(\.modelContext) private var modelContext
    @Query(sort: \TaskItem.createdAt, order: .reverse) private var allTasks: [TaskItem]

    @State private var showingEditor = false
    @State private var editingTask: TaskItem?

    private var overdue: [TaskItem] {
        let startOfToday = Calendar.current.startOfDay(for: Date())
        return allTasks.filter { !$0.isCompleted && ($0.dueDate.map { $0 < startOfToday } ?? false) }
    }

    private var today: [TaskItem] {
        let cal = Calendar.current
        return allTasks.filter {
            guard !$0.isCompleted, let due = $0.dueDate else { return false }
            return cal.isDateInToday(due)
        }
    }

    private var upcoming: [TaskItem] {
        let cal = Calendar.current
        let startOfTomorrow = cal.startOfDay(for: cal.date(byAdding: .day, value: 1, to: Date())!)
        return allTasks.filter {
            guard !$0.isCompleted, let due = $0.dueDate else { return false }
            return due >= startOfTomorrow
        }
    }

    private var noDate: [TaskItem] {
        allTasks.filter { !$0.isCompleted && $0.dueDate == nil }
    }

    private var completed: [TaskItem] {
        allTasks.filter(\.isCompleted)
    }

    var body: some View {
        NavigationStack {
            Group {
                if allTasks.isEmpty {
                    emptyState
                } else {
                    taskList
                }
            }
            .background(palette.base)
            .scrollContentBackground(.hidden)
            .navigationTitle("Tasks")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Done") { dismiss() }
                }
                ToolbarItem(placement: .primaryAction) {
                    Button {
                        editingTask = nil
                        showingEditor = true
                    } label: {
                        Image(systemName: "plus")
                    }
                    .accessibilityLabel("Add task")
                }
            }
            .sheet(isPresented: $showingEditor) {
                TaskEditorSheet(task: editingTask) { task in
                    modelContext.insert(task)
                    try? modelContext.save()
                    Task { await TaskReminderScheduler.schedule(task) }
                } onUpdate: { task in
                    try? modelContext.save()
                    Task { await TaskReminderScheduler.schedule(task) }
                }
            }
        }
    }

    private var emptyState: some View {
        ContentUnavailableView {
            Label("No tasks yet", systemImage: "checklist")
        } description: {
            Text("Add a task or ask Nexus to create one for you.")
        } actions: {
            Button("Add Task") {
                editingTask = nil
                showingEditor = true
            }
            .buttonStyle(.borderedProminent)
            .tint(palette.mauve)
        }
        .foregroundStyle(palette.text)
    }

    private var taskList: some View {
        List {
            if !overdue.isEmpty { section("Overdue", tasks: overdue) }
            if !today.isEmpty { section("Today", tasks: today) }
            if !upcoming.isEmpty { section("Upcoming", tasks: upcoming) }
            if !noDate.isEmpty { section("No date", tasks: noDate) }
            if !completed.isEmpty { section("Completed", tasks: completed) }
        }
        .listStyle(.insetGrouped)
    }

    private func section(_ title: String, tasks: [TaskItem]) -> some View {
        Section {
            ForEach(tasks) { task in
                TaskRow(task: task, onToggle: { toggle(task) }, onTap: { edit(task) })
                    .listRowBackground(palette.mantle)
            }
            .onDelete { indexSet in
                deleteTasks(tasks, at: indexSet)
            }
        } header: {
            Text(title)
                .foregroundStyle(palette.subtext0)
        }
    }

    private func toggle(_ task: TaskItem) {
        task.isCompleted.toggle()
        if task.isCompleted {
            task.completedAt = Date()
            TaskReminderScheduler.cancel(task)
        } else {
            task.completedAt = nil
            Task { await TaskReminderScheduler.schedule(task) }
        }
        try? modelContext.save()
        if settings.hapticsEnabled {
            let generator = UIImpactFeedbackGenerator(style: .light)
            generator.impactOccurred()
        }
    }

    private func edit(_ task: TaskItem) {
        editingTask = task
        showingEditor = true
    }

    private func deleteTasks(_ tasks: [TaskItem], at offsets: IndexSet) {
        for index in offsets {
            let task = tasks[index]
            TaskReminderScheduler.cancel(task)
            modelContext.delete(task)
        }
        try? modelContext.save()
    }
}

// MARK: - Task Row

private struct TaskRow: View {
    @Environment(\.palette) private var palette
    let task: TaskItem
    let onToggle: () -> Void
    let onTap: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Button(action: onToggle) {
                Image(systemName: task.isCompleted ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .foregroundStyle(task.isCompleted ? palette.green : priorityColor)
            }
            .buttonStyle(.plain)

            VStack(alignment: .leading, spacing: 2) {
                Text(task.title)
                    .font(.body)
                    .foregroundStyle(task.isCompleted ? palette.overlay1 : palette.text)
                    .strikethrough(task.isCompleted)
                if !task.notes.isEmpty {
                    Text(task.notes)
                        .font(.caption)
                        .foregroundStyle(palette.subtext0)
                        .lineLimit(2)
                }
                if let due = task.dueDate {
                    Text(due, style: .date)
                        .font(.caption2)
                        .foregroundStyle(palette.overlay2)
                    + Text(" · ")
                        .font(.caption2)
                        .foregroundStyle(palette.overlay2)
                    + Text(due, style: .time)
                        .font(.caption2)
                        .foregroundStyle(palette.overlay2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
            .onTapGesture(perform: onTap)
        }
    }

    private var priorityColor: Color {
        switch task.priority {
        case .high: palette.red
        case .normal: palette.blue
        case .low: palette.overlay1
        }
    }
}

// MARK: - Editor Sheet

private struct TaskEditorSheet: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.palette) private var palette

    let task: TaskItem?
    let onSave: (TaskItem) -> Void
    let onUpdate: (TaskItem) -> Void

    @State private var title = ""
    @State private var notes = ""
    @State private var hasDueDate = false
    @State private var dueDate = Date()
    @State private var priority: TaskPriority = .normal

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Title", text: $title)
                        .foregroundStyle(palette.text)
                    TextField("Notes", text: $notes, axis: .vertical)
                        .lineLimit(2...4)
                        .foregroundStyle(palette.text)
                }
                .listRowBackground(palette.mantle)

                Section {
                    Toggle("Due date", isOn: $hasDueDate)
                        .foregroundStyle(palette.text)
                    if hasDueDate {
                        DatePicker("Due", selection: $dueDate)
                            .foregroundStyle(palette.text)
                    }
                }
                .listRowBackground(palette.mantle)

                Section {
                    Picker("Priority", selection: $priority) {
                        Text("Low").tag(TaskPriority.low)
                        Text("Normal").tag(TaskPriority.normal)
                        Text("High").tag(TaskPriority.high)
                    }
                    .pickerStyle(.segmented)
                }
                .listRowBackground(palette.mantle)
            }
            .scrollContentBackground(.hidden)
            .background(palette.base)
            .navigationTitle(task == nil ? "New Task" : "Edit Task")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") { save() }
                        .disabled(title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
            }
            .onAppear {
                if let task {
                    title = task.title
                    notes = task.notes
                    priority = task.priority
                    if let due = task.dueDate {
                        hasDueDate = true
                        dueDate = due
                    }
                }
            }
        }
    }

    private func save() {
        let trimmed = title.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        if let task {
            task.title = trimmed
            task.notes = notes
            task.priority = priority
            task.dueDate = hasDueDate ? dueDate : nil
            onUpdate(task)
        } else {
            let newTask = TaskItem(
                title: trimmed,
                notes: notes,
                dueDate: hasDueDate ? dueDate : nil,
                priority: priority
            )
            onSave(newTask)
        }
        dismiss()
    }
}