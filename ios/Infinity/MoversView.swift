import SwiftUI

struct MoversView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.scenePhase) private var phase
    @AppStorage("market") private var chosenMarket = "spot"
    @AppStorage("universe") private var universe = "crypto"
    @State private var falling = false
    @State private var data: MoversResponse?
    @State private var setups: [String: SetupRead] = [:]
    @State private var bases: [String] = []
    @State private var names: [String: String] = [:]
    @State private var error: String?
    @State private var search = ""
    @State private var selected: CoinRef?

    /// Binance lists the stocks on spot only.
    private var market: String { universe == "stocks" ? "spot" : chosenMarket }

    var body: some View {
        NavigationSplitView {
            list
                .navigationTitle("Movers")
                .navigationSplitViewColumnWidth(min: 320, ideal: 380)
                .toolbar {
                    ToolbarItem(placement: .topBarLeading) { filterMenu }
                    ToolbarItem(placement: .principal) { ParadoxMark().frame(height: 26).accessibilityHidden(true) }
                    ToolbarItem(placement: .topBarTrailing) { AccountButton() }
                }
                .navigationBarTitleDisplayMode(.inline)
                .searchable(text: $search, prompt: "Find any coin or stock")
        } detail: {
            NavigationStack {
                if let selected { CoinView(coin: selected).id(selected) }
                else { StateView(title: "Pick a coin", detail: "Its chart and setups open here.").frame(maxHeight: .infinity).background(Ink.bg) }
            }
        }
        .task(id: "\(market)|\(universe)|\(phase == .active)") {
            guard phase == .active else { return }
            while !Task.isCancelled {
                await load()
                try? await Task.sleep(for: .seconds(60))
            }
        }
        .task(id: market) {
            if let r = try? await API.bases(market: market) { (bases, names) = (r.all, r.names) }
        }
        .onChange(of: chosenMarket) { reset() }
        .onChange(of: universe) { reset() }
        #if DEBUG
        .task { if Demo.on && UIDevice.current.userInterfaceIdiom == .pad { selected = CoinRef(symbol: "BTCUSDT", market: "spot") } }
        #endif
    }

    private var rows: [Mover] {
        guard let data else { return [] }
        return data.all ?? (falling ? data.losers : data.gainers) ?? []
    }

    private var matches: [String] {
        let q = search.trimmingCharacters(in: .whitespaces).uppercased()
        guard !q.isEmpty else { return [] }
        let hits = bases.filter { $0.contains(q) || (names[$0]?.uppercased().contains(q) ?? false) }
        return Array(hits.sorted { ($0 == q ? 0 : $0.hasPrefix(q) ? 1 : 2, $0) < ($1 == q ? 0 : $1.hasPrefix(q) ? 1 : 2, $1) }.prefix(40))
    }

    private var list: some View {
        List(selection: $selected) {
            if !search.isEmpty {
                ForEach(matches, id: \.self) { b in
                    NavigationLink(value: CoinRef(symbol: b + "USDT", market: market)) {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(b).font(.body.weight(.semibold))
                            if let n = names[b] { Text(n).font(.caption).foregroundStyle(Ink.dim) }
                        }
                    }
                        .listRowBackground(Ink.bg)
                }
                if matches.isEmpty { Text("Nothing on \(market) matches “\(search)”.").foregroundStyle(Ink.dim).listRowBackground(Ink.bg) }
            } else {
                if universe == "crypto" {
                    Picker("Direction", selection: $falling) {
                        Text("Gainers").tag(false)
                        Text("Losers").tag(true)
                    }
                    .pickerStyle(.segmented).listRowBackground(Ink.bg).listRowSeparator(.hidden)
                }
                if let error, data != nil {
                    Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg)
                }
                ForEach(rows) { m in
                    NavigationLink(value: CoinRef(symbol: m.symbol, market: market)) {
                        MoverRow(mover: m, setup: SetupLabel(setups[m.symbol]))
                    }
                    .listRowBackground(selected?.symbol == m.symbol ? Ink.panel : Ink.bg)
                    .listRowSeparatorTint(Ink.line)
                }
            }
        }
        .listStyle(.plain).scrollContentBackground(.hidden).background(Ink.bg)
        .overlay {
            if data == nil && search.isEmpty {
                if let error { StateView(title: "Movers didn't load", detail: error) { Task { await load() } } } else { ParadoxLoader() }
            }
        }
        .refreshable { await load() }
    }

    private var filterMenu: some View {
        Menu {
            if universe != "stocks" {
                Picker("Market", selection: $chosenMarket) {
                    Text("Spot").tag("spot")
                    Text("Futures").tag("futures")
                }
            }
            Picker("Show", selection: $universe) {
                Text("All crypto").tag("crypto")
                Text("Top 25 coins").tag("top")
                Text("Stocks").tag("stocks")
            }
        } label: {
            Label("Filter", systemImage: "line.3.horizontal.decrease").labelStyle(.iconOnly)
        }
    }

    private func reset() {
        data = nil
        setups = [:]
        error = nil
    }

    private func load() async {
        let m = market, u = universe
        do {
            let r = try await API.movers(market: m, universe: u)
            guard m == market, u == universe else { return }
            data = r
            error = nil
            let symbols = (r.all ?? ((r.gainers ?? []) + (r.losers ?? []))).map(\.symbol)
            // Setups are extra: prices stay on screen if they fail
            if !symbols.isEmpty, let s = try? await API.setups(symbols, market: m), m == market { setups.merge(s) { $1 } }
        } catch { if let t = session.text(for: error) { self.error = t } }
    }
}

struct MoverRow: View {
    var mover: Mover
    var setup: SetupLabel?
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 3) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(mover.name ?? mover.base).font(.body.weight(.semibold)).lineLimit(1)
                    Text(Fmt.volume(mover.quoteVolume)).font(.caption).foregroundStyle(Ink.dim)
                }
                HStack(spacing: 6) {
                    if mover.name != nil { Text(mover.base).font(.caption).foregroundStyle(Ink.dim) }
                    if let setup { setup.view }
                }
            }
            Spacer(minLength: 4)
            if let p = mover.rangePos { RangeTrack(pos: p) }
            VStack(alignment: .trailing, spacing: 3) {
                Text(Fmt.pct(mover.changePct)).font(.body.weight(.semibold)).foregroundStyle(Ink.change(mover.changePct))
                Text(Fmt.price(mover.lastPrice)).font(.caption).foregroundStyle(Ink.dim)
            }
            .monospacedDigit().frame(minWidth: 78, alignment: .trailing)
        }
        .padding(.vertical, 5)
        .accessibilityElement(children: .combine)
    }
}
