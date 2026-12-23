import SwiftUI

struct PaperView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.scenePhase) private var phase
    @State private var stats: PaperStats?
    @State private var trades: [PaperTrade] = []
    @State private var error: String?
    @State private var run = "current"      // "current", "all" or a run number

    var body: some View {
        NavigationStack {
            List {
                if let stats {
                    if let error { Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg) }
                    PaperHeader(stats: stats).listRowBackground(Ink.bg).listRowSeparator(.hidden)
                    section("Open", trades.filter { $0.status == "open" }, empty: "No open trades. Start one from any coin with Paper buy or Paper sell.")
                    section("Waiting to fill", trades.filter { $0.status == "pending" })
                    results(stats)
                    section("History", trades.filter { !$0.isActive })
                }
            }
            .listStyle(.plain).scrollContentBackground(.hidden).background(Ink.bg)
            .overlay {
                if stats == nil {
                    if let error { StateView(title: "Paper trading didn't load", detail: error) { Task { await load() } } } else { ParadoxLoader() }
                }
            }
            .navigationTitle("Paper")
            .navigationDestination(for: Int.self) { id in
                PaperTradeView(id: id, first: trades.first { $0.id == id }) { await load() }
            }
            .navigationDestination(for: CoinRef.self) { CoinView(coin: $0) }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { AccountButton() }
                ToolbarItem(placement: .topBarTrailing) { if let stats, stats.runs.count > 1 { runMenu(stats) } }
            }
            .refreshable { await load() }
        }
        .task(id: "\(run)|\(phase == .active)") {
            guard phase == .active else { return }
            while !Task.isCancelled {
                await load()
                try? await Task.sleep(for: .seconds(30))
            }
        }
    }

    private func runMenu(_ s: PaperStats) -> some View {
        Menu {
            Picker("Run", selection: $run) {
                Text("Current run").tag("current")
                ForEach(s.runs.filter { $0 != s.currentRun }.reversed(), id: \.self) { Text("Run \($0)").tag("\($0)") }
                Text("All runs").tag("all")
            }
        } label: { Text(run == "current" ? "Current run" : run == "all" ? "All runs" : "Run \(run)") }
    }

    @ViewBuilder private func section(_ title: String, _ list: [PaperTrade], empty: String? = nil) -> some View {
        if !list.isEmpty || empty != nil {
            Section(title) {
                if list.isEmpty, let empty { Text(empty).font(.subheadline).foregroundStyle(Ink.dim).listRowBackground(Ink.bg) }
                ForEach(list) { t in
                    NavigationLink(value: t.id) { PaperRow(trade: t) }
                        .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
                }
            }
        }
    }

    @ViewBuilder private func results(_ s: PaperStats) -> some View {
        if s.n > 0 {
            Section("What worked") {
                Breakdown(title: "By system status at entry", groups: s.byStatus ?? [:]) { trendText($0 == "none" ? "Not known" : $0) }
                Breakdown(title: "By risk rules", groups: s.byRules ?? [:]) { $0 == "followed" ? "Followed" : "Broken" }
                Breakdown(title: "By coin", groups: s.bySymbol ?? [:]) { $0 }
                Breakdown(title: "By side", groups: s.bySide ?? [:]) { $0 == "LONG" ? "Long" : "Short" }
            }
            .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
        }
    }

    private func load() async {
        let r = run
        do {
            async let t = API.paperTrades(["run": r])
            // the stats route takes a number or "all"; an empty value means the current run
            let s = try await API.paperStats(run: r == "current" ? "" : r)
            let list = try await t
            guard r == run else { return }
            stats = s
            trades = list
            error = nil
        } catch { if let text = session.text(for: error) { self.error = text } }
    }
}

/// Balance, the curve that led to it, and four figures.
struct PaperHeader: View {
    var stats: PaperStats
    var body: some View {
        let equity = stats.equity ?? stats.startEquity
        VStack(alignment: .leading, spacing: 16) {
            VStack(alignment: .leading, spacing: 3) {
                Text("Practice balance").font(.subheadline).foregroundStyle(Ink.dim)
                Text("$" + Fmt.plain(equity, 2)).font(.system(.largeTitle, weight: .bold)).monospacedDigit()
                HStack(spacing: 14) {
                    let closed = stats.totalPnl ?? 0
                    Text("\(Fmt.usd(closed)) closed").foregroundStyle(Ink.change(closed))
                    if let o = stats.openPnlUsd, o != 0 { Text("\(Fmt.usd(o)) open").foregroundStyle(Ink.change(o)) }
                }
                .font(.subheadline.weight(.semibold)).monospacedDigit()
            }
            if let c = stats.curve, c.count > 1 {
                EquityCurve(values: c.compactMap { $0.count > 1 ? $0[1] : nil }, start: stats.startEquity).frame(height: 110)
            }
            if stats.n > 0 {
                HStack(alignment: .top) {
                    fact("Trades", "\(stats.n)")
                    fact("Win rate", stats.winRate.map { Fmt.plain($0, 0) + "%" } ?? "—")
                    fact("Average", stats.avgR.map(Fmt.r) ?? "—")
                    fact("Max drop", stats.maxDrawdownPct.map { Fmt.plain($0) + "%" } ?? "—")
                }
                if stats.n < 20 {
                    Text("Fewer than 20 closed trades, so these figures can still change a lot.").font(.caption).foregroundStyle(Ink.dim)
                }
            }
        }
        .padding(.vertical, 6)
    }
    private func fact(_ k: String, _ v: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(k).font(.caption).foregroundStyle(Ink.dim)
            Text(v).font(.subheadline.weight(.semibold)).monospacedDigit()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

struct EquityCurve: View {
    var values: [Double]
    var start: Double
    var body: some View {
        Canvas { ctx, size in
            let lo = min(values.min() ?? 0, start), hi = max(values.max() ?? 1, start)
            let span = max(hi - lo, 0.01), h = size.height - 12
            func y(_ v: Double) -> CGFloat { 6 + CGFloat((hi - v) / span) * h }
            func x(_ i: Int) -> CGFloat { 5 + CGFloat(i) / CGFloat(max(1, values.count - 1)) * (size.width - 10) }
            ctx.stroke(Path { $0.move(to: CGPoint(x: 0, y: y(start))); $0.addLine(to: CGPoint(x: size.width, y: y(start))) },
                       with: .color(Ink.dim.opacity(0.6)), style: StrokeStyle(lineWidth: 1, dash: [2, 4]))
            var line = Path()
            for (i, v) in values.enumerated() {
                let p = CGPoint(x: x(i), y: y(v))
                if i == 0 { line.move(to: p) } else { line.addLine(to: p) }
            }
            // the logo's band: a white line with a dark core
            ctx.stroke(line, with: .color(.white), style: StrokeStyle(lineWidth: 5, lineCap: .round, lineJoin: .round))
            ctx.stroke(line, with: .color(Ink.bg), style: StrokeStyle(lineWidth: 2, lineCap: .round, lineJoin: .round))
        }
        .accessibilityElement()
        .accessibilityLabel("Balance from \(Fmt.plain(start, 0)) to \(Fmt.plain(values.last ?? start, 0)) dollars")
    }
}

struct Breakdown: View {
    var title: String
    var groups: [String: PaperSummary]
    var label: (String) -> String
    var body: some View {
        DisclosureGroup {
            ForEach(groups.sorted { $0.value.n > $1.value.n }, id: \.key) { k, v in
                HStack {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(label(k)).font(.subheadline)
                        Text("\(v.n) \(v.n == 1 ? "trade" : "trades"), \(Fmt.plain(v.winRate ?? 0, 0))% won").font(.caption).foregroundStyle(Ink.dim)
                    }
                    Spacer()
                    VStack(alignment: .trailing, spacing: 2) {
                        Text(Fmt.r(v.totalR ?? 0)).font(.subheadline.weight(.semibold)).foregroundStyle(Ink.change(v.totalR ?? 0))
                        Text(Fmt.usd(v.totalPnl ?? 0)).font(.caption).foregroundStyle(Ink.dim)
                    }
                    .monospacedDigit()
                }
                .padding(.vertical, 3)
            }
        } label: { Text(title) }
    }
}

struct PaperRow: View {
    var trade: PaperTrade
    var body: some View {
        let r = trade.live?.r ?? trade.rMultiple, pnl = trade.live?.pnlUsd ?? trade.pnlUsd
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 7) {
                Text(trade.ticker).font(.body.weight(.semibold))
                Text(trade.side.title).font(.subheadline.weight(.semibold)).foregroundStyle(trade.side == .LONG ? Ink.up : Ink.down)
                Spacer()
                if let r { Text(Fmt.r(r)).font(.body.weight(.semibold)).foregroundStyle(Ink.change(r)).monospacedDigit() }
                else if let e = trade.start { Text("at \(Fmt.price(e))").font(.subheadline).monospacedDigit() }
            }
            if trade.status == "open" { TradeTrack(trade: trade) }
            HStack {
                Text(detail)
                Spacer()
                if let pnl { Text(Fmt.usd(pnl)) }
            }
            .font(.caption).foregroundStyle(Ink.dim).monospacedDigit()
            if trade.isActive { StopTargetMoney(trade: trade, font: .caption) }
        }
        .padding(.vertical, 5)
    }
    private var detail: String {
        if trade.status == "open" { return trade.live?.price.map { "Now \(Fmt.price($0))" } ?? "No price right now" }
        if trade.status == "pending" { return "Stop \(Fmt.price(trade.stop)), target \(Fmt.price(trade.tp))" }
        return [trade.outcome, trade.closedMs.map(Fmt.when)].compactMap { $0 }.joined(separator: ", ")
    }
}

/// What the stop would cost and the target would pay, in dollars.
struct StopTargetMoney: View {
    var trade: PaperTrade
    var font: Font
    var body: some View {
        if let lose = trade.pnlAtStop, let win = trade.pnlAtTarget {
            HStack {
                Text("Stop ").foregroundStyle(Ink.dim) + Text(Fmt.usd(lose)).foregroundStyle(Ink.change(lose)).fontWeight(.semibold)
                Spacer()
                Text("Target ").foregroundStyle(Ink.dim) + Text(Fmt.usd(win)).foregroundStyle(Ink.change(win)).fontWeight(.semibold)
            }
            .font(font).monospacedDigit()
        }
    }
}

/// Stop on the left, target on the right (for shorts too): a tick at the entry, a dot at price.
struct TradeTrack: View {
    var trade: PaperTrade
    private func place(_ p: Double) -> CGFloat {
        let span = trade.tp - trade.stop
        return span == 0 ? 0 : CGFloat(min(1, max(0, (p - trade.stop) / span)))
    }
    var body: some View {
        GeometryReader { g in
            let w = g.size.width, e = place(trade.start ?? trade.stop), p = place(trade.live?.price ?? trade.start ?? trade.stop)
            ZStack(alignment: .leading) {
                Capsule().fill(Ink.line).frame(height: 3)
                Rectangle().fill(p >= e ? Ink.up : Ink.down).frame(width: abs(p - e) * w, height: 3).offset(x: min(p, e) * w)
                Rectangle().fill(.white).frame(width: 2, height: 10).offset(x: e * w - 1)
                Circle().fill(.white).frame(width: 9, height: 9).offset(x: min(w - 9, max(0, p * w - 4.5)))
            }
            .frame(maxHeight: .infinity)
        }
        .frame(height: 12)
        .accessibilityElement()
        .accessibilityLabel("Price is \(Int(place(trade.live?.price ?? 0) * 100)) percent of the way from stop to target")
    }
}

struct PaperTradeView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.dismiss) private var dismiss
    var id: Int
    var first: PaperTrade?
    var changed: () async -> Void

    @State private var tradingView = false
    @State private var asking = false
    @State private var editing = false
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            if let t = first {
                VStack(alignment: .leading, spacing: 20) {
                    top(t)
                    if t.status == "open" {
                        VStack(spacing: 4) {
                            TradeTrack(trade: t)
                            HStack {
                                Text("Stop \(Fmt.price(t.stop))")
                                Spacer()
                                Text("Target \(Fmt.price(t.tp))")
                            }
                            .font(.caption).foregroundStyle(Ink.dim).monospacedDigit()
                        }
                    }
                    if t.isActive { outcomes(t) }
                    if let error { Text(error).font(.subheadline).foregroundStyle(Ink.down) }
                    if t.isActive { actions(t) }
                    facts(t)
                    if let w = t.warnings, !w.isEmpty { block("Rules this trade broke", w.map(Fmt.sentence)) }
                    if let n = t.note, !n.isEmpty { block("Note", [n]) }
                    if t.ambiguous == true {
                        Text("Price reached the stop and the target in the same minute, or the stop in the minute it filled. The stop was counted.")
                            .font(.caption).foregroundStyle(Ink.dim)
                    }
                    NavigationLink(value: CoinRef(symbol: t.symbol, market: t.market)) {
                        Label("Open the \(t.ticker) chart", systemImage: "chart.xyaxis.line").font(.subheadline.weight(.semibold))
                    }
                    Button("TradingView chart", systemImage: "arrow.up.left.and.arrow.down.right") { tradingView = true }
                        .font(.subheadline.weight(.semibold))
                        .fullScreenCover(isPresented: $tradingView) { TradingViewScreen(coin: CoinRef(symbol: t.symbol, market: t.market)) }
                }
                .padding(16).frame(maxWidth: 640).frame(maxWidth: .infinity)
            } else {
                StateView(title: "This trade is no longer in the list")
            }
        }
        .background(Ink.bg.ignoresSafeArea())
        .navigationTitle(first.map { "\($0.ticker) \($0.side.title.lowercased())" } ?? "Trade").navigationBarTitleDisplayMode(.inline)
        .refreshable { await changed() }
        .sheet(isPresented: $editing) { if let t = first { PaperEditView(trade: t) { await changed() } } }
    }

    @ViewBuilder private func outcomes(_ t: PaperTrade) -> some View {
        if let lose = t.pnlAtStop, let win = t.pnlAtTarget {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 12) {
                    outcome("If the stop hits", lose, t.stop)
                    outcome("If the target hits", win, t.tp)
                }
                Text("After trading fees.").font(.caption).foregroundStyle(Ink.dim)
            }
        }
    }

    private func outcome(_ title: String, _ money: Double, _ price: Double) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(title).font(.caption).foregroundStyle(Ink.dim)
            Text(Fmt.usd(money)).font(.title2.weight(.bold)).foregroundStyle(Ink.change(money)).lineLimit(1).minimumScaleFactor(0.7)
            Text("at \(Fmt.price(price))").font(.caption).foregroundStyle(Ink.dim)
        }
        .monospacedDigit().padding(14).frame(maxWidth: .infinity, alignment: .leading)
        .background(Ink.panel, in: RoundedRectangle(cornerRadius: 14))
        .accessibilityElement(children: .combine)
    }

    private func top(_ t: PaperTrade) -> some View {
        let r = t.live?.r ?? t.rMultiple, pnl = t.live?.pnlUsd ?? t.pnlUsd
        return VStack(alignment: .leading, spacing: 3) {
            Text(t.outcome).font(.subheadline).foregroundStyle(Ink.dim)
            HStack(alignment: .firstTextBaseline, spacing: 10) {
                Text(r.map(Fmt.r) ?? "—").font(.system(.largeTitle, weight: .bold)).foregroundStyle(r.map(Ink.change) ?? .white)
                if let pnl { Text(Fmt.usd(pnl)).font(.headline).foregroundStyle(Ink.change(pnl)) }
            }
            .monospacedDigit()
        }
    }

    private func actions(_ t: PaperTrade) -> some View {
        HStack(spacing: 12) {
            Button("Change stop or target") { editing = true }.buttonStyle(.bordered)
            Button(t.status == "open" ? "Close now" : "Cancel order", role: .destructive) { asking = true }.buttonStyle(.bordered)
        }
        .disabled(busy)
        .confirmationDialog(t.status == "open" ? "Close this practice trade at the current price?" : "Cancel this practice order?",
                            isPresented: $asking, titleVisibility: .visible) {
            Button(t.status == "open" ? "Close trade" : "Cancel order", role: .destructive) { act(t.status == "open" ? "close" : "cancel") }
            Button("Keep it", role: .cancel) {}
        }
    }

    private func act(_ action: String) {
        busy = true
        error = nil
        Task {
            do { try await API.paperAction(id, action) } catch { self.error = session.text(for: error) }
            await changed()
            busy = false
        }
    }

    private func facts(_ t: PaperTrade) -> some View {
        var rows: [(String, String)] = []
        if t.status == "open", let p = t.live?.price { rows.append(("Price now", Fmt.price(p))) }
        if let e = t.start { rows.append((t.entry == nil ? "Limit" : "Entry", Fmt.price(e))) }
        if let x = t.exitPrice { rows.append(("Exit", Fmt.price(x))) }
        rows.append(("Stop", Fmt.price(t.stop)))
        rows.append(("Target", Fmt.price(t.tp)))
        if let p = t.positionUsd { rows.append(("Position", "$" + Fmt.plain(p, 0) + (t.leverage.map { ", \(Fmt.plain($0, 0))x" } ?? ""))) }
        if let r = t.riskUsd { rows.append(("Chosen risk", "$" + Fmt.plain(r, 0))) }
        if let c = t.createdMs { rows.append(("Placed", Fmt.when(c))) }
        if let c = t.closedMs { rows.append(("Ended", Fmt.when(c))) }
        if let s = t.snapshot?.scenarioStatus { rows.append(("System at entry", trendText(s))) }
        if let d = t.snapshot?.dailyState { rows.append(("Daily trend at entry", trendText(d))) }
        return VStack(spacing: 0) {
            ForEach(rows, id: \.0) { r in
                HStack {
                    Text(r.0).foregroundStyle(Ink.dim)
                    Spacer()
                    Text(r.1).fontWeight(.semibold).monospacedDigit()
                }
                .font(.subheadline).padding(.vertical, 9)
                if r.0 != rows.last?.0 { Divider().overlay(Ink.line) }
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 6)
        .background(Ink.panel, in: RoundedRectangle(cornerRadius: 16))
    }

    private func block(_ title: String, _ lines: [String]) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(title).font(.subheadline.weight(.semibold))
            ForEach(lines, id: \.self) { Text($0).font(.subheadline).foregroundStyle(Ink.dim) }
        }
    }
}

struct PaperEditView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.dismiss) private var dismiss
    var trade: PaperTrade
    var saved: () async -> Void
    @State private var stop = ""
    @State private var target = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                if let error { Text(error).foregroundStyle(Ink.down).listRowBackground(Ink.panel) }
                Section {
                    PriceField(label: "Stop", text: $stop)
                    PriceField(label: "Target", text: $target)
                } footer: {
                    Text(trade.status == "open" ? "R stays measured against your original stop." : "The order is sized again for the new stop.")
                }
                .listRowBackground(Ink.panel)
            }
            .scrollContentBackground(.hidden).background(Ink.bg)
            .navigationTitle("Stop and target").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("Save", action: save).disabled(busy || changes.isEmpty) }
            }
        }
        .presentationDetents([.medium]).preferredColorScheme(.dark)
        .onAppear {
            stop = Fmt.price(trade.stop)
            target = Fmt.price(trade.tp)
        }
    }

    /// Only what was changed is sent, so a shortened price on screen never replaces the exact one.
    private var changes: [String: Any] {
        guard let s = Fmt.parse(stop), let t = Fmt.parse(target) else { return [:] }
        var out: [String: Any] = [:]
        if stop != Fmt.price(trade.stop) { out["stop"] = s }
        if target != Fmt.price(trade.tp) { out["tp"] = t }
        return out
    }

    private func save() {
        busy = true
        error = nil
        Task {
            do {
                try await API.paperAction(trade.id, "edit", changes)
                await saved()
                dismiss()
            } catch { self.error = session.text(for: error) }
            busy = false
        }
    }
}

struct PriceField: View {
    var label: String
    @Binding var text: String
    var body: some View {
        HStack {
            Text(label)
            TextField("Price", text: $text).keyboardType(.decimalPad).multilineTextAlignment(.trailing).monospacedDigit()
        }
    }
}
