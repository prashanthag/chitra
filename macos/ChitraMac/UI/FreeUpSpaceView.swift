import SwiftUI

/// Keeps a long list of folders from pushing the items off the page.
private struct FolderList<Content: View>: View {
    let scrolls: Bool
    @ViewBuilder let content: Content

    var body: some View {
        let rows = VStack(alignment: .leading, spacing: 8) { content }
        if scrolls { ScrollView { rows }.frame(height: 170) } else { rows }
    }
}

struct FreeUpSpaceView: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var sync: SyncEngine

    @State private var selectedKeys: Set<String> = []
    @State private var filterSource: String = "all" // "all" | "photos" | "folder"
    @State private var searchText: String = ""
    @State private var working = false
    @State private var confirmDelete = false
    @State private var folderPendingDelete: FolderBackupSummary? = nil
    @State private var statusBanner: String? = nil

    private var filtered: [BackedUpRecord] {
        sync.backedUpItems.filter { item in
            let srcOk = filterSource == "all" || item.sourceKind == filterSource
            let q = searchText.trimmingCharacters(in: .whitespacesAndNewlines)
            let qOk = q.isEmpty
                || item.fileName.localizedCaseInsensitiveContains(q)
                || item.folderName.localizedCaseInsensitiveContains(q)
            return srcOk && qOk
        }
    }

    private var totalReclaimableBytes: Int64 {
        filtered.reduce(0) { $0 + $1.size }
    }

    private var selectedRecords: [BackedUpRecord] {
        filtered.filter { selectedKeys.contains($0.sourceKey) }
    }

    private var selectedBytes: Int64 {
        selectedRecords.reduce(0) { $0 + $1.size }
    }

    var body: some View {
        VStack(spacing: 0) {
            // Top summary & action bar
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Free Up Space")
                            .font(.title2.bold())
                        Text("\(filtered.count) backed-up item(s) still on this Mac · \(formatBytes(totalReclaimableBytes)) reclaimable")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button {
                        Task {
                            working = true
                            do {
                                let res = try await sync.verifyOnServer(filtered)
                                statusBanner = "Verified \(res.confirmed.count) of \(filtered.count) item(s) on server."
                                    + (res.notOnServer.isEmpty ? "" : " \(res.notOnServer.count) not found there.")
                                    + (res.unreadable.isEmpty ? "" : " \(res.unreadable.count) could not be read.")
                            } catch {
                                statusBanner = error.localizedDescription
                            }
                            working = false
                        }
                    } label: {
                        Label("Verify on Server", systemImage: "checkmark.shield")
                    }
                    .disabled(working || sync.deleteStatus != nil || filtered.isEmpty)

                    Button(role: .destructive) {
                        confirmDelete = true
                    } label: {
                        Label(
                            selectedRecords.isEmpty
                                ? "Delete Selected"
                                : "Delete \(selectedRecords.count) (\(formatBytes(selectedBytes)))",
                            systemImage: "trash"
                        )
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(.red)
                    .disabled(working || sync.deleteStatus != nil || selectedRecords.isEmpty)
                }

                HStack(spacing: 10) {
                    Picker("Source", selection: $filterSource) {
                        Text("All").tag("all")
                        Text("Apple Photos").tag("photos")
                        Text("Local Folders").tag("folder")
                    }
                    .pickerStyle(.segmented)
                    .labelsHidden()
                    .fixedSize()

                    TextField("Filter by filename or folder…", text: $searchText)
                        .textFieldStyle(.roundedBorder)

                    Button(selectedRecords.count == filtered.count && !filtered.isEmpty ? "Deselect All" : "Select All") {
                        if selectedRecords.count == filtered.count {
                            selectedKeys.removeAll()
                        } else {
                            selectedKeys = Set(filtered.map(\.sourceKey))
                        }
                    }
                    .disabled(filtered.isEmpty)
                }

                if let banner = sync.deleteStatus ?? statusBanner {
                    Text(banner)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }

                if filterSource != "photos" {
                    GroupBox {
                        FolderList(scrolls: sync.folderSummaries.count > 4) {
                            if sync.folderSummaries.isEmpty {
                                Text(settings.watchedFolders.isEmpty ? "No local folders added yet."
                                     : settings.watchedFolders.contains { FileManager.default.fileExists(atPath: $0) } ? "Reading the folders…"
                                     : "The folders cannot be found. Is their drive connected?")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            ForEach(sync.folderSummaries) { folder in
                                HStack(spacing: 10) {
                                    Image(systemName: "folder.fill")
                                        .foregroundStyle(folder.isFullyBackedUp ? .green : .orange)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(folder.folderName)
                                            .font(.callout.bold())
                                        Text(folder.folderPath)
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                            .lineLimit(1)
                                            .truncationMode(.middle)
                                    }
                                    Spacer()
                                    if folder.isFullyBackedUp {
                                        Label("All \(folder.totalMediaCount) backed up", systemImage: "checkmark.circle.fill")
                                            .font(.caption)
                                            .foregroundStyle(.green)
                                    } else {
                                        Label("\(folder.backedUpCount)/\(folder.totalMediaCount) backed up", systemImage: "exclamationmark.triangle.fill")
                                            .font(.caption)
                                            .foregroundStyle(.orange)
                                    }
                                    if folder.nonMediaCount > 0 {
                                        Text("+\(folder.nonMediaCount) other")
                                            .font(.caption2)
                                            .foregroundStyle(.secondary)
                                    }
                                    Text(formatBytes(folder.totalBytes))
                                        .font(.caption.monospacedDigit())
                                        .foregroundStyle(.secondary)
                                        .frame(width: 68, alignment: .trailing)
                                    Button(role: .destructive) {
                                        folderPendingDelete = folder
                                    } label: {
                                        Label(folder.keepReason == nil ? "Delete Folder" : "Delete Backed-Up Files", systemImage: "trash")
                                    }
                                    .buttonStyle(.bordered)
                                    .tint(.red)
                                    .disabled(working || sync.deleteStatus != nil || sync.progress.running || folder.totalMediaCount == 0)
                                }
                            }
                        }
                        .padding(4)
                    } label: {
                        HStack {
                            Text("Folders")
                            Spacer()
                            AddFolderButton { statusBanner = $0 }
                        }
                    }
                }
            }
            .padding(16)
            .fixedSize(horizontal: false, vertical: true)

            Divider()

            if filtered.isEmpty {
                ContentUnavailableView(
                    "No Local Backed-Up Items",
                    systemImage: "checkmark.circle",
                    description: Text("Run Sync first. Once photos are confirmed on your Chitra server, they appear here so you can safely delete local copies.")
                )
            } else {
                List(filtered) { item in
                    HStack(spacing: 10) {
                        Toggle("", isOn: Binding(
                            get: { selectedKeys.contains(item.sourceKey) },
                            set: { on in
                                if on { selectedKeys.insert(item.sourceKey) }
                                else { selectedKeys.remove(item.sourceKey) }
                            }
                        ))
                        .toggleStyle(.checkbox)
                        .labelsHidden()

                        LocalThumbnailView(record: item)

                        VStack(alignment: .leading, spacing: 2) {
                            Text(item.fileName)
                                .font(.body)
                                .lineLimit(1)
                            HStack(spacing: 6) {
                                Text(item.sourceKind == "photos" ? "Apple Photos" : "Folder")
                                    .font(.caption2)
                                    .padding(.horizontal, 5)
                                    .padding(.vertical, 1)
                                    .background(Color.secondary.opacity(0.15))
                                    .clipShape(RoundedRectangle(cornerRadius: 4))
                                Text(item.folderName)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }

                        Spacer()

                        if sync.verifiedKeys.contains(item.sourceKey) {
                            Label("Verified", systemImage: "checkmark.shield.fill")
                                .font(.caption)
                                .foregroundStyle(.green)
                        }

                        Text(formatBytes(item.size))
                            .font(.caption.monospacedDigit())
                            .foregroundStyle(.secondary)
                            .frame(width: 72, alignment: .trailing)
                    }
                    .padding(.vertical, 2)
                }
            }
        }
        .navigationTitle("Free Up Space")
        .onAppear { sync.refreshBackedUpList() }
        .confirmationDialog(
            "Delete \(selectedRecords.count) backed-up item(s) from this Mac?",
            isPresented: $confirmDelete,
            titleVisibility: .visible
        ) {
            Button("Verify on Server & Delete (\(formatBytes(selectedBytes)))", role: .destructive) {
                let toDelete = selectedRecords
                Task {
                    working = true
                    let res = await sync.verifyAndDelete(toDelete)
                    selectedKeys.removeAll()
                    statusBanner = res.message
                    working = false
                }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Chitra will re-verify every selected file against your server by content hash before removing it. Apple Photos items move to Recently Deleted; if you use iCloud Photos, they also disappear from iCloud and your other devices. Folder files move to macOS Trash.")
        }
        .confirmationDialog(
            folderPendingDelete?.deleteTitle ?? "",
            isPresented: Binding(
                get: { folderPendingDelete != nil },
                set: { if !$0 { folderPendingDelete = nil } }
            ),
            titleVisibility: .visible
        ) {
            if let folder = folderPendingDelete {
                Button(folder.deleteButton, role: .destructive) {
                    let targetPath = folder.folderPath
                    folderPendingDelete = nil
                    Task {
                        working = true
                        let res = await sync.verifyAndTrashFolder(at: targetPath)
                        statusBanner = res.message
                        working = false
                    }
                }
            }
            Button("Cancel", role: .cancel) { folderPendingDelete = nil }
        } message: {
            if let folder = folderPendingDelete {
                Text(folder.deleteExplanation)
            }
        }
    }

    private func formatBytes(_ bytes: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
    }
}
