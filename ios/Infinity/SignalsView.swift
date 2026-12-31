import SwiftUI

struct SignalsView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.scenePhase) private var phase
    @State private var quotes: [String: QuotesResponse.Quote] = [:]
    @State private var setups: [String: SetupRead]?
    @State private var signals: [SignalRow] = []
    @State private var error: String?
    @State private var breaks: [StructureBreak]?
    @State private var breaksAt = Date.distantPast
    @State private var allBreaks = false
    @State private var h4: [String: String] = [:]

    /// The coins the server watches for Price Action signals.
    private let coins = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XAUTUSDT"]

    var body: some View {
        NavigationStack {
            List {
                if let setups {
                    if let error { Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg) }
                    Section("Now") { ForEach(coins, id: \.self) { coinRow($0, setups[$0]) } }
                    Section { breakRows } header: { Text("Breaks of structure (BOS)") } footer: {
                        Text("Last 20 days, on closed candles. A break is not an entry: wait for the pullback and a confirmation.")
                    }
                    Section("Past signals") {
                        if signals.isEmpty {
                            Text("None recorded yet.").foregroundStyle(Ink.dim).listRowBackground(Ink.bg)
                        }
                        ForEach(signals) { signalRow($0) }
                    }
                }
            }
            .listStyle(.plain).scrollContentBackground(.hidden).background(Ink.bg)
            .overlay {
                if setups == nil {
                    if let error { StateView(title: "Signals didn't load", detail: error) { Task { await load() } } } else { ParadoxLoader() }
                }
            }
            .navigationTitle("Signals")
            .navigationDestination(for: CoinRef.self) { CoinView(coin: $0) }
            .toolbar { ToolbarItem(placement: .topBarLeading) { AccountButton() } }
            .refreshable {
                breaksAt = .distantPast
                await load()
            }
        }
        .task(id: phase == .active) {
            guard phase == .active else { return }
            while !Task.isCancelled {
                await load()
                try? await Task.sleep(for: .seconds(120))
            }
        }
    }

    private func coinRow(_ symbol: String, _ s: SetupRead?) -> some View {
        let ref = CoinRef(symbol: symbol, market: "spot")
        return NavigationLink(value: ref) {
            HStack {
                VStack(alignment: .leading, spacing: 3) {
                    Text(ref.ticker).font(.body.weight(.semibold))
                    HStack(spacing: 14) {
                        mini("Daily", Trend(s?.dailyState))
                        mini("4H", Trend(h4[symbol]))
                    }
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 3) {
                    Text(quotes[symbol].map { Fmt.price($0.lastPrice) } ?? "—").font(.body.weight(.semibold)).monospacedDigit()
                    if let l = SetupLabel(s) { l.view } else { Text("Unavailable").font(.caption).foregroundStyle(Ink.dim) }
                }
            }
            .padding(.vertical, 5)
        }
        .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
    }

    @ViewBuilder private func mini(_ name: String, _ t: Trend?) -> some View {
        if let t {
            HStack(spacing: 5) {
                Text(name).font(.caption).foregroundStyle(Ink.dim)
                TrendGlyph(trend: t, width: 1.6).frame(width: 30, height: 18)
            }
            .accessibilityElement().accessibilityLabel("\(name) trend: \(t.title)")
        }
    }

    @ViewBuilder private var breakRows: some View {
        let list = breaks ?? []
        if breaks == nil { Text("Loading…").foregroundStyle(Ink.dim).listRowBackground(Ink.bg) }
        else if list.isEmpty { Text("None in the last 20 days.").foregroundStyle(Ink.dim).listRowBackground(Ink.bg) }
        ForEach(allBreaks ? list : Array(list.prefix(5))) { breakRow($0) }
        if list.count > 5 {
            Button(allBreaks ? "Show fewer" : "Show all \(list.count)") { allBreaks.toggle() }
                .font(.subheadline.weight(.semibold)).listRowBackground(Ink.bg)
        }
    }

    private func breakRow(_ b: StructureBreak) -> some View {
        NavigationLink(value: CoinRef(symbol: b.symbol, market: "spot")) {
            HStack(alignment: .firstTextBaseline) {
                VStack(alignment: .leading, spacing: 3) {
                    HStack(alignment: .firstTextBaseline, spacing: 7) {
                        Text(CoinRef(symbol: b.symbol, market: "spot").ticker).font(.body.weight(.semibold))
                        Text(b.up ? "BOS up" : "BOS down").font(.subheadline.weight(.semibold)).foregroundStyle(b.up ? Ink.up : Ink.down)
                    }
                    Text("Closed \(b.up ? "above" : "below") \(Fmt.price(b.level))").font(.caption).monospacedDigit()
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 3) {
                    Text(b.daily ? "Daily" : "4H").font(.subheadline.weight(.semibold))
                    Text(b.closed.formatted(.dateTime.day().month(.abbreviated).hour().minute())).font(.caption).foregroundStyle(Ink.dim)
                }
            }
            .padding(.vertical, 5)
        }
        .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
    }

    /// The watched coins and every coin with an active alert, like the server's BOS messages.
    /// New breaks appear only when a 4H candle closes, so reading them every 10 minutes is enough.
    private func loadBreaks() async {
        guard Date().timeIntervalSince(breaksAt) > 600 else { return }
        let alerts = ((try? await API.alerts()) ?? []).filter(\.isActive).map(\.symbol)
        let symbols = coins + Array(Set(alerts).subtracting(coins).sorted().prefix(15))
        var out: [StructureBreak] = []
        var answered = 0
        await withTaskGroup(of: (String, String?, [StructureBreak])?.self) { g in
            for s in symbols {
                g.addTask {
                    guard let r = try? await API.coin(s, market: "spot"), let c = r.chart else { return nil }
                    return (s, c.h4State, (c.events ?? []).compactMap { StructureBreak(symbol: s, event: $0) })
                }
            }
            for await r in g {
                if let r {
                    h4[r.0] = r.1
                    out += r.2
                    answered += 1
                }
            }
        }
        guard answered > 0, !Task.isCancelled else { return }       // keep the old list if nothing answered
        breaks = out.sorted { $0.closed > $1.closed }
        breaksAt = Date()
    }

    private func signalRow(_ s: SignalRow) -> some View {
        let long = s.side == "LONG"
        return NavigationLink(value: CoinRef(symbol: s.symbol, market: "spot")) {
            VStack(alignment: .leading, spacing: 5) {
                HStack(alignment: .firstTextBaseline) {
                    Text(s.ticker).font(.body.weight(.semibold))
                    Text(long ? "Long" : "Short").font(.subheadline.weight(.semibold)).foregroundStyle(long ? Ink.up : Ink.down)
                    Spacer()
                    Text("Grade \(s.grade), \(Fmt.plain(s.r))R").font(.subheadline).monospacedDigit()
                }
                Text("Entry \(Fmt.price(s.entry)), stop \(Fmt.price(s.stop)), target \(Fmt.price(s.tp))")
                    .font(.caption).monospacedDigit()
                if let d = Fmt.date(s.barTime) {
                    Text(d.formatted(.dateTime.day().month(.abbreviated).hour().minute())).font(.caption).foregroundStyle(Ink.dim)
                }
            }
            .padding(.vertical, 5)
        }
        .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
    }

    private func load() async {
        async let q = try? API.quotes(coins, market: "spot")
        async let past = try? API.signals()
        do {
            setups = try await API.setups(coins, market: "spot")
            error = nil
        } catch { if let t = session.text(for: error) { self.error = t } }
        if let new = await q { quotes = new }
        if let new = await past { signals = new }
        await loadBreaks()
    }
}

struct StructureBreak: Identifiable, Sendable {
    var symbol: String
    var up: Bool
    var daily: Bool
    var level: Double
    var closed: Date
    var id: String { "\(symbol)|\(daily)|\(closed.timeIntervalSince1970)" }

    /// nil for a CHoCH: only breaks in the direction of the structure are listed.
    init?(symbol: String, event: ChartData.Event) {
        guard event.type == "BOS_UP" || event.type == "BOS_DN" else { return nil }
        self.symbol = symbol
        up = event.type == "BOS_UP"
        daily = event.tf == "1D"
        level = event.level
        closed = Date(timeIntervalSince1970: event.t / 1000 + (daily ? 86_400 : 14_400))
    }
}
