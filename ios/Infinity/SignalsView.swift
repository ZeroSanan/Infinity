import SwiftUI

struct SignalsView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.scenePhase) private var phase
    @State private var quotes: [String: QuotesResponse.Quote] = [:]
    @State private var setups: [String: SetupRead]?
    @State private var signals: [SignalRow] = []
    @State private var error: String?

    /// The coins the server watches for Price Action signals.
    private let coins = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "ZECUSDT", "XAUTUSDT"]

    var body: some View {
        NavigationStack {
            List {
                if let setups {
                    if let error { Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg) }
                    Section("Now") { ForEach(coins, id: \.self) { coinRow($0, setups[$0]) } }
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
            .refreshable { await load() }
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
                    Text("Daily: \(trendText(s?.dailyState).lowercased())").font(.caption).foregroundStyle(Ink.dim)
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
    }
}
