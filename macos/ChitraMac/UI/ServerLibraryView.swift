import AppKit
import SwiftUI

struct ServerLibraryView: View {
    @EnvironmentObject var settings: AppSettings

    @State private var items: [MediaItem] = []
    @State private var total: Int = 0
    @State private var query: String = ""
    @State private var loading = false
    @State private var errorText: String? = nil

    private let columns = [GridItem(.adaptive(minimum: 140, maximum: 180), spacing: 6)]

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                TextField("Search Chitra library…", text: $query)
                    .textFieldStyle(.roundedBorder)
                    .onSubmit { Task { await load() } }
                Button("Search") { Task { await load() } }
                Spacer()
                Text("\(total) items")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Button {
                    if let url = URL(string: settings.serverURL) {
                        NSWorkspace.shared.open(url)
                    }
                } label: {
                    Label("Open Web UI", systemImage: "safari")
                }
            }
            .padding(12)

            Divider()

            if loading && items.isEmpty {
                ProgressView("Loading library…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let err = errorText, items.isEmpty {
                ContentUnavailableView("Could Not Load Library", systemImage: "wifi.exclamationmark", description: Text(err))
            } else {
                ScrollView {
                    LazyVGrid(columns: columns, spacing: 6) {
                        ForEach(items) { item in
                            ServerThumbTile(item: item, serverURL: settings.serverURL)
                        }
                    }
                    .padding(10)
                }
            }
        }
        .navigationTitle("Library")
        .task(id: settings.serverURL) {
            await load()
        }
    }

    private func load() async {
        loading = true
        errorText = nil
        do {
            let page = try await ChitraAPI(serverURL: settings.serverURL)
                .media(page: 1, perPage: 120, query: query.isEmpty ? nil : query)
            items = page.items
            total = page.total
        } catch {
            errorText = error.localizedDescription
        }
        loading = false
    }
}

private struct ServerThumbTile: View {
    let item: MediaItem
    let serverURL: String
    @State private var nsImage: NSImage? = nil

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            Color.black.opacity(0.25)
            if let nsImage {
                Image(nsImage: nsImage)
                    .resizable()
                    .scaledToFill()
            } else {
                ProgressView().controlSize(.small)
            }
            if item.kind == "video" {
                Image(systemName: "play.fill")
                    .font(.caption)
                    .padding(5)
                    .background(.black.opacity(0.6))
                    .foregroundStyle(.white)
                    .clipShape(Circle())
                    .padding(6)
            }
        }
        .frame(height: 150)
        .clipped()
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .help(item.name)
        .task(id: "\(item.id)-\(item.editVersion ?? 0)") {
            guard let url = Urls.thumb(serverURL, item.id, version: item.editVersion, w: 320),
                  let data = await ChitraAPI(serverURL: serverURL).fetchImageData(url: url),
                  let img = NSImage(data: data)
            else { return }
            nsImage = img
        }
    }
}
