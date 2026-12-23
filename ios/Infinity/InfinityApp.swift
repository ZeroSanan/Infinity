import SwiftUI
import WidgetKit

@main
struct InfinityApp: App {
    @StateObject private var session = SessionModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(session)
                .preferredColorScheme(.dark)
                .tint(.white)
                .background(Ink.bg.ignoresSafeArea())
        }
    }
}

@MainActor
final class SessionModel: ObservableObject {
    enum Tab: Hashable { case movers, alerts, signals, paper, news }

    @Published private(set) var login: Vault.Login?
    @Published var tab: Tab = .movers
    @Published var notice: String?

    init() { login = Vault.login }

    var signedIn: Bool {
        #if DEBUG
        if Demo.on { return Demo.screen != "login" }
        #endif
        return login != nil
    }

    func signIn(server: String, user: String, password: String) async throws {
        guard let url = API.serverURL(server) else {
            throw APIError.message("Enter the address of your dashboard. It must use https.")
        }
        let l = try await API.signIn(server: url, user: user, password: password)
        Vault.login = l
        guard Vault.login == l else { throw APIError.message("The iPhone's keychain refused to save the login.") }
        notice = nil
        login = l
        WidgetCenter.shared.reloadAllTimelines()
    }

    func signOut(_ why: String? = nil) {
        Vault.login = nil
        Vault.alertsCache = nil
        login = nil
        notice = why
        WidgetCenter.shared.reloadAllTimelines()
    }

    /// Text to show for an error; nil when nothing should be shown (cancelled, or signed out).
    func text(for error: Error) -> String? {
        if error is CancellationError || (error as? URLError)?.code == .cancelled { return nil }
        if case APIError.signedOut = error {
            signOut(error.localizedDescription)
            return nil
        }
        return error.localizedDescription
    }
}

struct RootView: View {
    @EnvironmentObject private var session: SessionModel

    var body: some View {
        if session.signedIn { content } else { LoginView() }
    }

    @ViewBuilder private var content: some View {
        #if DEBUG
        if Demo.on && Demo.screen == "coin" {
            NavigationStack { CoinView(coin: CoinRef(symbol: "BTCUSDT", market: "spot")) }
        } else if Demo.on && Demo.screen == "ticket" {
            NavigationStack { CoinView(coin: CoinRef(symbol: "BTCUSDT", market: "spot"), openTicket: .LONG) }
        } else if Demo.on && Demo.screen == "widget" {
            WidgetPreviewScreen()
        } else { tabs }
        #else
        tabs
        #endif
    }

    private var tabs: some View {
        TabView(selection: $session.tab) {
            MoversView().tabItem { Label("Movers", systemImage: "arrow.up.arrow.down") }.tag(SessionModel.Tab.movers)
            AlertsView().tabItem { Label("Alerts", systemImage: "bell") }.tag(SessionModel.Tab.alerts)
            SignalsView().tabItem { Label("Signals", systemImage: "waveform.path.ecg") }.tag(SessionModel.Tab.signals)
            PaperView().tabItem { Label("Paper", systemImage: "doc.text") }.tag(SessionModel.Tab.paper)
            NewsView().tabItem { Label("News", systemImage: "newspaper") }.tag(SessionModel.Tab.news)
        }
        .onOpenURL { if $0.host == "alerts" { session.tab = .alerts } }
        #if DEBUG
        .onAppear {
            guard Demo.on else { return }
            if Demo.screen == "alerts" { session.tab = .alerts }
            if Demo.screen == "signals" { session.tab = .signals }
            if Demo.screen == "paper" { session.tab = .paper }
            if Demo.screen == "news" { session.tab = .news }
        }
        #endif
    }
}

#if DEBUG
struct WidgetPreviewScreen: View {
    @State private var alerts: [PriceAlert] = []
    var body: some View {
        VStack(spacing: 24) {
            AlertsWidgetView(alerts: alerts, size: .small).padding(16).frame(width: 164, height: 164)
                .background(Ink.bg, in: RoundedRectangle(cornerRadius: 24))
            AlertsWidgetView(alerts: alerts, size: .medium).padding(16).frame(width: 346, height: 164)
                .background(Ink.bg, in: RoundedRectangle(cornerRadius: 24))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color(white: 0.4).ignoresSafeArea())
        .task { alerts = ((try? await API.alerts()) ?? []).filter(\.isActive).sorted(by: PriceAlert.nearestFirst) }
    }
}
#endif
