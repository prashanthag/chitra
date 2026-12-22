import AppKit
import SwiftUI

struct SyncDashboardView: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var sync: SyncEngine
    @State private var folderPendingDelete: FolderBackupSummary? = nil
    @State private var folderActionMessage: String? = nil
    @State private var deletingFolder = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                // Header card
                GroupBox {
                    VStack(alignment: .leading, spacing: 12) {
                        HStack {
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Mac Photo Sync")
                                    .font(.title2.bold())
                                Text(sync.serverInfoText)
                                    .font(.subheadline)
                                    .foregroundStyle(.secondary)
                            }
                            Spacer()
                            if sync.progress.running {
                                Button("Stop") { sync.stopSync() }
                                    .buttonStyle(.bordered)
                            } else {
                                Button {
                                    sync.startSync()
                                } label: {
                                    Label("Sync Now", systemImage: "arrow.triangle.2.circlepath")
                                }
                                .buttonStyle(.borderedProminent)
                                .disabled(sync.serverHealthy != true)
                            }
                        }

                        if sync.progress.running {
                            VStack(alignment: .leading, spacing: 6) {
                                ProgressView(
                                    value: sync.progress.total > 0 ? Double(sync.progress.processed) : 0,
                                    total: Double(max(1, sync.progress.total))
                                )
                                HStack {
                                    Text(sync.progress.phase)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                    Spacer()
                                    Text("\(sync.progress.processed)/\(sync.progress.total) · ↑ \(sync.progress.uploaded) · ✓ \(sync.progress.alreadyOnServer) · ✕ \(sync.progress.failed)")
                                        .font(.caption.monospacedDigit())
                                }
                                if let text = sync.progress.fileProgressText {
                                    HStack {
                                        ProgressView(
                                            value: Double(min(sync.progress.fileSent, sync.progress.fileTotal)),
                                            total: Double(sync.progress.fileTotal)
                                        )
                                        .controlSize(.small)
                                        Text(text)
                                            .font(.caption.monospacedDigit())
                                            .foregroundStyle(.secondary)
                                    }
                                }
                            }
                        } else if let summary = sync.lastSyncSummary {
                            Text("Last sync: \(summary)")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }

                        if let auth = sync.authState, auth.authRequired, auth.user == nil {
                            Label("This server requires sign-in. Open Settings → Account to sign in.", systemImage: "lock.fill")
                                .font(.caption)
                                .foregroundStyle(.orange)
                        }
                    }
                    .padding(6)
                }

                // Sources: Apple Photos Library
                GroupBox("Apple Photos Library") {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Toggle("Sync Apple Photos Library", isOn: $settings.syncPhotosLibrary)
                            Spacer()
                            if !sync.photosAuthorized {
                                Button("Grant Photos Access") {
                                    Task { await sync.requestPhotosPermission() }
                                }
                                .buttonStyle(.bordered)
                            } else {
                                Label("Access granted", systemImage: "checkmark.circle.fill")
                                    .font(.caption)
                                    .foregroundStyle(.green)
                            }
                        }

                        if sync.photosAuthorized && settings.syncPhotosLibrary {
                            if sync.albums.isEmpty {
                                Text("Will sync all photos in your Apple Photos Library.")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            } else {
                                Text(settings.selectedAlbumIds.isEmpty
                                     ? "Syncing entire Photos Library (select specific albums below to filter):"
                                     : "Syncing \(settings.selectedAlbumIds.count) selected album(s):")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)

                                LazyVGrid(columns: [GridItem(.adaptive(minimum: 180))], alignment: .leading, spacing: 6) {
                                    ForEach(sync.albums) { album in
                                        let isOn = settings.selectedAlbumIds.contains(album.id)
                                        Toggle("\(album.title) (\(album.count))", isOn: Binding(
                                            get: { isOn },
                                            set: { checked in
                                                if checked { settings.selectedAlbumIds.insert(album.id) }
                                                else { settings.selectedAlbumIds.remove(album.id) }
                                            }
                                        ))
                                        .toggleStyle(.checkbox)
                                    }
                                }
                            }
                        }
                    }
                    .padding(6)
                }

                // Sources: Local Mac Folders
                GroupBox("Local Mac Folders") {
                    VStack(alignment: .leading, spacing: 10) {
                        HStack {
                            Text("Sync any folder on your Mac (e.g. Pictures, Desktop, external drives).")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            Spacer()
                            Button {
                                pickFolder()
                            } label: {
                                Label("Add Folder…", systemImage: "folder.badge.plus")
                            }
                        }

                        if settings.watchedFolders.isEmpty {
                            Text("No local folders added yet.")
                                .font(.caption)
                                .foregroundStyle(.tertiary)
                        } else {
                            ForEach(settings.watchedFolders, id: \.self) { folder in
                                let summary = sync.folderSummaries.first(where: { $0.folderPath == folder })
                                HStack(spacing: 8) {
                                    Image(systemName: "folder.fill")
                                        .foregroundStyle(summary?.isFullyBackedUp == true ? .green : .blue)
                                    Text(folder)
                                        .font(.callout)
                                        .lineLimit(1)
                                        .truncationMode(.middle)
                                    Spacer()
                                    if let summary {
                                        Text(summary.isFullyBackedUp
                                             ? "All \(summary.totalMediaCount) backed up"
                                             : "\(summary.backedUpCount)/\(summary.totalMediaCount) backed up")
                                            .font(.caption)
                                            .foregroundStyle(summary.isFullyBackedUp ? .green : .secondary)
                                        if summary.totalMediaCount > 0 {
                                            Button(role: .destructive) {
                                                folderPendingDelete = summary
                                            } label: {
                                                Label(summary.keepReason == nil ? "Delete Folder" : "Delete Backed-Up Files", systemImage: "trash")
                                            }
                                            .buttonStyle(.bordered)
                                            .controlSize(.small)
                                            .tint(.red)
                                            .disabled(deletingFolder || sync.deleteStatus != nil || sync.progress.running)
                                        }
                                    }
                                    Button(role: .destructive) {
                                        settings.removeFolder(folder)
                                        sync.refreshFolderSummaries()
                                    } label: {
                                        Image(systemName: "minus.circle")
                                    }
                                    .buttonStyle(.plain)
                                    .help("Stop watching folder (keeps files on disk)")
                                }
                            }
                            if let msg = sync.deleteStatus ?? folderActionMessage {
                                Text(msg)
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                        }
                    }
                    .padding(6)
                }

                // Activity log
                GroupBox("Activity Log") {
                    if sync.logs.isEmpty {
                        Text("No sync activity yet.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(6)
                    } else {
                        VStack(alignment: .leading, spacing: 3) {
                            ForEach(sync.logs.prefix(25), id: \.self) { line in
                                Text(line)
                                    .font(.caption.monospaced())
                                    .foregroundStyle(.secondary)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                            }
                        }
                        .padding(6)
                    }
                }
            }
            .padding(20)
        }
        .navigationTitle("Sync")
        .onAppear { sync.refreshFolderSummaries() }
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
                    let target = folder.folderPath
                    folderPendingDelete = nil
                    Task {
                        deletingFolder = true
                        let res = await sync.verifyAndTrashFolder(at: target)
                        folderActionMessage = res.message
                        deletingFolder = false
                    }
                }
            }
            Button("Cancel", role: .cancel) { folderPendingDelete = nil }
        } message: {
            if let folder = folderPendingDelete {
                Text(folder.deleteExplanation)
            }
        }
        .toolbar {
            ToolbarItem {
                Button {
                    Task { await sync.refreshServerAndAuth() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                }
                .help("Refresh server status")
            }
        }
    }

    private func pickFolder() {
        let panel = NSOpenPanel()
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        panel.prompt = "Add Folder"
        if panel.runModal() == .OK {
            for url in panel.urls {
                settings.addFolder(url.path)
            }
            sync.refreshFolderSummaries()
        }
    }
}
