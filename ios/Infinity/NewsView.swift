import SafariServices
import SwiftUI

struct NewsView: View {
    private enum Feed: String, CaseIterable {
        case crypto = "Crypto", all = "All markets", events = "Events"
    }
    @State private var feed: Feed = .crypto

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("Show", selection: $feed) {
                    ForEach(Feed.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented).padding(.horizontal, 16).padding(.vertical, 8)
                switch feed {
                case .crypto: NewsFeed(options: ["feedMode": "market", "market": "crypto"]).id(feed)
                case .all: NewsFeed(options: ["feedMode": "all_symbols"]).id(feed)
                case .events: EventsList()
                }
            }
            .background(Ink.bg.ignoresSafeArea())
            .navigationTitle("News").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .topBarLeading) { AccountButton() } }
        }
    }
}

struct CoinNewsView: View {
    @Environment(\.dismiss) private var dismiss
    var coin: CoinRef
    var body: some View {
        NavigationStack {
            NewsFeed(options: ["feedMode": "symbol", "symbol": coin.tradingView])
                .background(Ink.bg.ignoresSafeArea())
                .navigationTitle("\(coin.ticker) news").navigationBarTitleDisplayMode(.inline)
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } } }
        }
        .preferredColorScheme(.dark)
    }
}

/// TradingView's headline feed. A tapped story opens on top of the app.
struct NewsFeed: View {
    private struct Story: Identifiable {
        var url: URL
        var id: String { url.absoluteString }
    }
    var options: [String: String]

    @State private var failed = false
    @State private var attempt = 0
    @State private var loadedAt = Date()
    @State private var story: Story?

    var body: some View {
        Group {
            if failed {
                StateView(title: "The news didn't load", detail: "Check your connection and try again.", retry: reload).frame(maxHeight: .infinity)
            } else {
                TradingViewWeb(html: html, base: Vault.login?.server, link: { story = Story(url: $0) }) { failed = true }.id(attempt)
            }
        }
        .toolbar { ToolbarItem(placement: .primaryAction) { Button("Refresh", systemImage: "arrow.clockwise", action: reload) } }
        .onAppear { if Date().timeIntervalSince(loadedAt) > 600 { reload() } }     // back after a while: fresh headlines
        .fullScreenCover(item: $story) { SafariPage(url: $0.url).ignoresSafeArea() }
    }

    private func reload() {
        failed = false
        attempt += 1
        loadedAt = Date()
    }

    private var html: String {
        var o: [String: Any] = ["displayMode": "regular", "colorTheme": "dark", "isTransparent": true,
                                "width": "100%", "height": "100%", "locale": "en"]
        for (k, v) in options { o[k] = v }
        return TradingViewWeb.page(script: "timeline", options: o)
    }
}

struct SafariPage: UIViewControllerRepresentable {
    var url: URL
    func makeUIViewController(context: Context) -> SFSafariViewController {
        let v = SFSafariViewController(url: url)
        v.preferredBarTintColor = UIColor(Ink.bg)
        v.preferredControlTintColor = .white
        return v
    }
    func updateUIViewController(_ v: SFSafariViewController, context: Context) {}
}

// MARK: Upcoming events (from the dashboard)

struct MarketEvent: Decodable {
    var title: String
    var impact: String?
    var at: String
    var timeKnown: Bool?
    var detail: String?
    var coin: String?
}

private struct EventsResponse: Decodable {
    var status: String
    var message: String?
    var events: [MarketEvent]?
}

struct EventsList: View {
    @EnvironmentObject private var session: SessionModel
    @State private var events: [MarketEvent]?
    @State private var error: String?

    var body: some View {
        List {
            if let error, events != nil { Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg) }
            ForEach(Array((events ?? []).enumerated()), id: \.offset) { _, e in row(e) }
        }
        .listStyle(.plain).scrollContentBackground(.hidden)
        .overlay {
            if let events, events.isEmpty { StateView(title: "Nothing scheduled in the next 45 days") }
            else if events == nil {
                if let error { StateView(title: "Events didn't load", detail: error) { Task { await load() } } } else { ParadoxLoader() }
            }
        }
        .refreshable { await load() }
        .task { await load() }
    }

    private func row(_ e: MarketEvent) -> some View {
        let date = Fmt.date(e.at)
        return HStack(alignment: .top, spacing: 14) {
            VStack(spacing: 0) {
                Text(date.map { $0.formatted(.dateTime.day()) } ?? "–").font(.title3.weight(.semibold)).monospacedDigit()
                Text(date.map { $0.formatted(.dateTime.month(.abbreviated)) } ?? "").font(.caption).foregroundStyle(Ink.dim)
            }
            .frame(width: 38)
            VStack(alignment: .leading, spacing: 3) {
                Text(e.title).font(.body.weight(.semibold))
                Text(when(e, date)).font(.caption).foregroundStyle(Ink.dim)
                if let d = e.detail, !d.isEmpty { Text(d).font(.caption).foregroundStyle(Ink.dim) }
                if e.impact == "high" { Text("High impact").font(.caption.weight(.semibold)).foregroundStyle(Ink.alert) }
            }
        }
        .padding(.vertical, 5).listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
        .accessibilityElement(children: .combine)
    }

    private func when(_ e: MarketEvent, _ date: Date?) -> String {
        guard let date else { return e.at }
        let day = date.formatted(.dateTime.weekday(.wide))
        let time = e.timeKnown == false ? "time not announced" : date.formatted(.dateTime.hour().minute())
        return [day, time, e.coin].compactMap { $0 }.joined(separator: ", ")
    }

    private func load() async {
        do {
            let r: EventsResponse = try await API.get("/api/events", ["days": "45"])
            guard r.status == "ok" else { throw APIError.message(r.message ?? "Events are unavailable right now.") }
            events = r.events ?? []
            error = nil
        } catch { if let t = session.text(for: error) { self.error = t } }
    }
}
