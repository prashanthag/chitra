import SwiftUI

enum SidebarSection: String, CaseIterable, Identifiable {
    case sync = "Sync"
    case freeUp = "Free Up Space"
    case library = "Library"
    case settings = "Settings"

    var id: String { rawValue }

    var symbol: String {
        switch self {
        case .sync: return "arrow.triangle.2.circlepath"
        case .freeUp: return "trash.circle"
        case .library: return "photo.on.rectangle.angled"
        case .settings: return "gearshape"
        }
    }
}

struct MainView: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var sync: SyncEngine
    @State private var selection: SidebarSection = .sync

    var body: some View {
        NavigationSplitView {
            List(SidebarSection.allCases, selection: $selection) { section in
                NavigationLink(value: section) {
                    HStack {
                        Label(section.rawValue, systemImage: section.symbol)
                        Spacer()
                        if section == .freeUp && !sync.backedUpItems.isEmpty {
                            Text("\(sync.backedUpItems.count)")
                                .font(.caption2.monospacedDigit())
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.accentColor.opacity(0.2))
                                .clipShape(Capsule())
                        }
                    }
                }
            }
            .listStyle(.sidebar)
            .navigationTitle("Chitra")
            .safeAreaInset(edge: .bottom) {
                VStack(alignment: .leading, spacing: 4) {
                    HStack(spacing: 6) {
                        Circle()
                            .fill(sync.serverHealthy == true ? Color.green : (sync.serverHealthy == false ? Color.red : Color.orange))
                            .frame(width: 8, height: 8)
                        Text(sync.serverHealthy == true ? "Connected" : "Offline")
                            .font(.caption.bold())
                    }
                    Text(settings.serverURL)
                        .font(.caption2)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
            }
        } detail: {
            switch selection {
            case .sync:
                SyncDashboardView()
            case .freeUp:
                FreeUpSpaceView()
            case .library:
                ServerLibraryView()
            case .settings:
                MacSettingsView()
            }
        }
    }
}
