import SwiftUI
import PhotosUI
import UIKit

struct ComposerView: View {
    @Binding var text: String
    let isStreaming: Bool
    let onSend: (String, [Data]) -> Void
    let onStop: () -> Void

    @Environment(\.palette) private var palette
    @Environment(AppSettings.self) private var settings
    @FocusState private var focused: Bool
    @State private var pickerItems: [PhotosPickerItem] = []
    @State private var images: [Data] = []
    @State private var showCamera = false
    @State private var showPhotoLibrary = false

    private var canSend: Bool {
        !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || !images.isEmpty
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            if !images.isEmpty {
                attachments
            }
            TextField("Message Nexus", text: $text, axis: .vertical)
                .lineLimit(1...6)
                .font(.body)
                .foregroundStyle(palette.text)
                .focused($focused)
                .submitLabel(.return)

            HStack(spacing: 14) {
                Menu {
                    if CameraPicker.isAvailable {
                        Button {
                            showCamera = true
                        } label: {
                            Label("Take photo", systemImage: "camera")
                        }
                    }
                    if images.count < 4 {
                        Button {
                            showPhotoLibrary = true
                        } label: {
                            Label("Choose from library", systemImage: "photo.on.rectangle")
                        }
                    }
                } label: {
                    Image(systemName: "plus")
                        .font(.system(size: 16, weight: .semibold))
                        .foregroundStyle(palette.subtext0)
                        .frame(width: 32, height: 32)
                        .background(palette.surface1, in: Circle())
                }
                .accessibilityLabel("Attach photos")

                Spacer()

                if isStreaming {
                    Button(action: onStop) {
                        Image(systemName: "stop.fill")
                            .font(.system(size: 13, weight: .bold))
                            .foregroundStyle(palette.crust)
                            .frame(width: 32, height: 32)
                            .background(palette.text, in: Circle())
                    }
                    .accessibilityLabel("Stop generating")
                } else {
                    Button(action: send) {
                        Image(systemName: "arrow.up")
                            .font(.system(size: 15, weight: .bold))
                            .foregroundStyle(canSend ? palette.crust : palette.overlay0)
                            .frame(width: 32, height: 32)
                            .background(canSend ? palette.mauve : palette.surface1, in: Circle())
                    }
                    .disabled(!canSend)
                    .accessibilityLabel("Send")
                }
            }
        }
        .padding(.horizontal, 14)
        .padding(.top, 12)
        .padding(.bottom, 10)
        .background(palette.surface0, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 24, style: .continuous).strokeBorder(palette.surface1))
        .padding(.horizontal, 12)
        .padding(.bottom, 8)
        .padding(.top, 4)
        .animation(.easeInOut(duration: 0.15), value: isStreaming)
        .onChange(of: pickerItems) { _, items in
            Task { await loadImages(items) }
        }
        .fullScreenCover(isPresented: $showCamera) {
            CameraPicker { data in
                images = Array((images + [data]).prefix(4))
            }
            .ignoresSafeArea()
        }
        .photosPicker(
            isPresented: $showPhotoLibrary,
            selection: $pickerItems,
            maxSelectionCount: max(1, 4 - images.count),
            matching: .images
        )
    }

    private var attachments: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(Array(images.enumerated()), id: \.offset) { index, data in
                    if let image = UIImage(data: data) {
                        Image(uiImage: image)
                            .resizable()
                            .scaledToFill()
                            .frame(width: 60, height: 60)
                            .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
                            .overlay(alignment: .topTrailing) {
                                Button {
                                    images.remove(at: index)
                                } label: {
                                    Image(systemName: "xmark.circle.fill")
                                        .symbolRenderingMode(.palette)
                                        .foregroundStyle(palette.text, palette.crust)
                                }
                                .offset(x: 5, y: -5)
                                .accessibilityLabel("Remove photo")
                            }
                    }
                }
            }
            .padding(.top, 6)
            .padding(.trailing, 6)
        }
    }

    private func send() {
        guard canSend, !isStreaming else { return }
        if settings.hapticsEnabled {
            UIImpactFeedbackGenerator(style: .light).impactOccurred()
        }
        onSend(text, images)
        text = ""
        images = []
        pickerItems = []
    }

    private func loadImages(_ items: [PhotosPickerItem]) async {
        guard !items.isEmpty else { return }
        var loaded: [Data] = []
        for item in items {
            if let data = try? await item.loadTransferable(type: Data.self),
               let jpeg = Self.downscaledJPEG(data) {
                loaded.append(jpeg)
            }
        }
        images = Array((images + loaded).prefix(4))
        pickerItems = []
    }

    static func downscaledJPEG(_ data: Data, maxDimension: CGFloat = 1024) -> Data? {
        guard let image = UIImage(data: data) else { return nil }
        let size = image.size
        let scale = min(1, maxDimension / max(size.width, size.height))
        let target = CGSize(width: size.width * scale, height: size.height * scale)
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1
        let rendered = UIGraphicsImageRenderer(size: target, format: format).image { _ in
            image.draw(in: CGRect(origin: .zero, size: target))
        }
        return rendered.jpegData(compressionQuality: 0.7)
    }
}
