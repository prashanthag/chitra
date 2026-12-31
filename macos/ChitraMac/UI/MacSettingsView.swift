import SwiftUI

struct MacSettingsView: View {
    @EnvironmentObject var settings: AppSettings
    @EnvironmentObject var sync: SyncEngine

    @State private var urlDraft: String = ""
    @State private var loginName: String = ""
    @State private var loginPassword: String = ""
    @State private var authMessage: String? = nil
    @State private var confirmClearLedger = false

    var body: some View {
        Form {
            Section("Server") {
                HStack {
                    TextField("Server URL", text: $urlDraft)
                        .textFieldStyle(.roundedBorder)
                    Button("Save & Test") {
                        let clean = urlDraft.trimmingCharacters(in: .whitespacesAndNewlines)
                        guard let u = URL(string: clean), let scheme = u.scheme?.lowercased(),
                              (scheme == "http" || scheme == "https"), u.host != nil else {
                            authMessage = "URL must start with http:// or https://"
                            return
                        }
                        if clean != settings.serverURL {
                            AuthToken.current = nil
                        }
                        settings.serverURL = clean
                        Task { await sync.refreshServerAndAuth() }
                    }
                    .buttonStyle(.borderedProminent)
                }
                Text(sync.serverInfoText)
                    .font(.caption)
                    .foregroundStyle(sync.serverHealthy == true ? .green : .secondary)
            }

            Section("Account") {
                if let user = sync.authState?.user {
                    HStack {
                        Label("Signed in as \(user.name) (\(user.role))", systemImage: "person.crop.circle.fill")
                        Spacer()
                        Button("Sign Out") {
                            Task { await sync.logout() }
                        }
                    }
                } else if sync.authState?.authRequired == true {
                    TextField("Username", text: $loginName)
                    SecureField("Password", text: $loginPassword)
                    HStack {
                        Button("Sign In") {
                            Task {
                                authMessage = nil
                                do {
                                    try await sync.login(name: loginName.trimmingCharacters(in: .whitespaces), password: loginPassword)
                                    loginPassword = ""
                                    authMessage = "Signed in"
                                } catch {
                                    authMessage = "Sign in failed: \(error.localizedDescription)"
                                }
                            }
                        }
                        .buttonStyle(.borderedProminent)
                        if let msg = authMessage {
                            Text(msg).font(.caption).foregroundStyle(.secondary)
                        }
                    }
                } else {
                    Text(sync.serverHealthy == true ? "This server does not require login." : "The server does not answer.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            Section("Sync Preferences") {
                Toggle("Include videos", isOn: $settings.includeVideos)
                Picker("Auto-sync interval", selection: $settings.autoSyncMinutes) {
                    Text("Manual only").tag(0)
                    Text("Every 15 minutes").tag(15)
                    Text("Every 30 minutes").tag(30)
                    Text("Every hour").tag(60)
                }
                .onChange(of: settings.autoSyncMinutes) { _, _ in
                    sync.scheduleAutoSync()
                }
            }

            Section("Local Sync Ledger") {
                HStack {
                    Text("\(SyncLedger.shared.count(for: settings.serverURL)) backed-up item(s) recorded for this server.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    Spacer()
                    Button("Clear Ledger", role: .destructive) {
                        confirmClearLedger = true
                    }
                }
            }
        }
        .formStyle(.grouped)
        .navigationTitle("Settings")
        .onAppear { urlDraft = settings.serverURL }
        .confirmationDialog("Clear local sync ledger?", isPresented: $confirmClearLedger) {
            Button("Clear Ledger", role: .destructive) {
                SyncLedger.shared.clear(for: settings.serverURL)
                sync.refreshBackedUpList()
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This only clears the local record on this Mac; nothing is deleted from the server. The next sync will re-verify files via content hash.")
        }
    }
}
