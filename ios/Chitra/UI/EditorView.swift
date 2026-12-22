import SwiftUI

/// Server-side adjustments: the sliders post to /api/media/<id>/edit, which
/// rewrites the file in place and bumps edit_version so every cached
/// thumbnail busts.
struct EditorView: View {
    let item: MediaItem
    let serverURL: String
    var onSaved: () -> Void

    @Environment(\.dismiss) private var dismiss
    @State private var brightness: Double = 1.0
    @State private var contrast: Double = 1.0
    @State private var saturation: Double = 1.0
    @State private var sharpness: Double = 1.0
    @State private var warmth: Double = 0.0
    @State private var saving = false
    /// On the preview URL: new for every open and every server-side change, or
    /// the image cache would show an earlier state of the photo.
    @State private var version = UUID().uuidString
    @State private var errorMessage: String?

    private var api: PhotoAPI { PhotoAPI(baseUrl: serverURL) }

    private var previewURL: String {
        let isHEIC = ["heic", "heif"].contains(item.ext.trimmingCharacters(in: CharacterSet(charactersIn: ".")).lowercased())
        return Urls.full(serverURL, item.id, asJpeg: isHEIC) + (isHEIC ? "&" : "?") + "v=\(version)"
    }

    private func save(copy: Bool) {
        Task {
            saving = true
            errorMessage = nil
            do {
                try await api.edit(item.id, params: [
                    "brightness": .number(brightness),
                    "contrast": .number(contrast),
                    "saturation": .number(saturation),
                    "sharpness": .number(sharpness),
                    "warmth": .number(warmth),
                    "save_copy": .bool(copy),
                ])
                saving = false
                onSaved()
                dismiss()
            } catch {
                saving = false
                errorMessage = "Save failed"
            }
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            RemoteImage(url: previewURL, contentMode: .fit)
                .brightness((brightness - 1.0) * 0.45)
                .contrast(contrast)
                .saturation(saturation)
                .hueRotation(.degrees(warmth * -8.0))
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Color.black)

            if let errorMessage {
                Text(errorMessage)
                    .font(.caption)
                    .foregroundStyle(.red)
                    .padding(.top, 6)
            }

            ScrollView {
                VStack(spacing: 8) {
                    slider("Brightness", value: $brightness)
                    slider("Contrast", value: $contrast)
                    slider("Saturation", value: $saturation)
                    slider("Sharpness", value: $sharpness)
                    slider("Warmth", value: $warmth, range: -1...1)
                    HStack(spacing: 12) {
                        Button("Save Copy") { save(copy: true) }
                            .buttonStyle(.bordered)
                            .disabled(saving)
                        Button("Revert") {
                            Task {
                                saving = true
                                errorMessage = nil
                                do {
                                    try await api.revert(item.id)
                                    brightness = 1.0; contrast = 1.0; saturation = 1.0; sharpness = 1.0; warmth = 0.0
                                    version = UUID().uuidString
                                    onSaved()
                                } catch {
                                    errorMessage = "No original backup to revert"
                                }
                                saving = false
                            }
                        }
                        .buttonStyle(.bordered)
                        .disabled(saving)
                    }
                    .padding(.top, 6)
                }
                .padding(16)
            }
            .frame(maxHeight: 300)
        }
        .navigationTitle("Edit · \(item.name)")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button {
                    Task {
                        saving = true
                        errorMessage = nil
                        do {
                            try await api.edit(item.id, params: ["auto_enhance": .bool(true)])
                            version = UUID().uuidString
                            onSaved()
                        } catch {
                            errorMessage = "Auto-enhance failed"
                        }
                        saving = false
                    }
                } label: {
                    Image(systemName: "wand.and.stars")
                }
                .disabled(saving)

                Button {
                    save(copy: false)
                } label: {
                    Image(systemName: "checkmark")
                }
                .disabled(saving)
            }
        }
    }

    private func slider(_ label: String, value: Binding<Double>, range: ClosedRange<Double> = 0...2) -> some View {
        VStack(spacing: 2) {
            HStack {
                Text(label)
                Spacer()
                Text(String(format: "%.2f", value.wrappedValue))
                    .foregroundStyle(Palette.secondaryText)
                    .monospacedDigit()
            }
            .font(.subheadline)
            Slider(value: value, in: range, step: 0.05)
        }
    }
}
