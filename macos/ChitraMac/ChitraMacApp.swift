import SwiftUI

@main
struct ChitraMacApp: App {
    @StateObject private var settings = AppSettings.shared
    @StateObject private var sync = SyncEngine.shared

    var body: some Scene {
        WindowGroup("Chitra") {
            MainView()
                .environmentObject(settings)
                .environmentObject(sync)
                .frame(minWidth: 860, minHeight: 560)
                .task {
                    await sync.refreshServerAndAuth()
                    while (try? await Task.sleep(for: .seconds(30))) != nil { // nil: the window closed
                        await sync.refreshServerStatus()
                    }
                }
                .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
                    Task { await sync.refreshServerStatus() }
                }
        }
        .defaultSize(width: 1020, height: 680)

        MenuBarExtra {
            VStack(alignment: .leading, spacing: 6) {
                Text(sync.progress.running ? sync.progress.phase : (sync.lastSyncSummary ?? sync.serverInfoText))
                    .font(.caption)
                Divider()
                Button(sync.progress.running ? "Stop Sync" : "Sync Now") {
                    if sync.progress.running { sync.stopSync() }
                    else { sync.startSync() }
                }
                Button("Open Chitra in Browser") {
                    if let url = URL(string: settings.serverURL) {
                        NSWorkspace.shared.open(url)
                    }
                }
                Divider()
                Button("Quit Chitra") {
                    NSApplication.shared.terminate(nil)
                }
            }
            .padding(6)
        } label: {
            Image(systemName: sync.progress.running ? "arrow.triangle.2.circlepath.circle.fill" : "photo.on.rectangle.angled")
        }
    }
}
