import SwiftUI
import WidgetKit

struct CoinView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.horizontalSizeClass) private var width
    var coin: CoinRef
    var openTicket: TradeSide?      // demo screenshots only

    @AppStorage("chart.volume") private var showVolume = true
    @AppStorage("chart.stops") private var showStops = true
    @State private var liquidity: Liquidity?
    @State private var tradingView = false
    @State private var news = false
    @State private var trades: [PaperTrade] = []
    @State private var ticket: TicketDraft?
    @State private var data: CoinResponse?
    @State private var quote: QuotesResponse.Quote?
    @State private var alerts: [PriceAlert] = []
    @State private var error: String?
    @State private var side: SideKey = .bull
    @State private var bars = 60
    @State private var picked: Double?
    @State private var draft: AlertDraft?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                header
                tradingViewButtons
                if let chart = data?.chart {
                    chartBlock(chart)
                    sidePicker(chart)
                    if let p = plan(side, chart) { PlanCard(side: side, plan: p) }
                    paperButtons(chart)
                    trends(chart)
                    if let l = liquidity { MoneyCard(liquidity: l, volume: $showVolume, stops: $showStops) }
                } else if let error {
                    StateView(title: "The chart didn't load", detail: error) { Task { await load() } }
                } else if let data, data.status != "ok" {
                    StateView(title: data.status == "insufficient_history" ? "New listing" : "No chart",
                              detail: data.message)
                } else {
                    ParadoxLoader().frame(maxWidth: .infinity).padding(.vertical, 120)
                }
            }
            .padding(16)
            .frame(maxWidth: 1000).frame(maxWidth: .infinity)
        }
        .background(Ink.bg.ignoresSafeArea())
        .navigationTitle(coin.ticker).navigationBarTitleDisplayMode(.inline)
        .toolbar {
            Button("New alert", systemImage: "bell.badge") { newAlert(at: picked ?? quote?.lastPrice) }
        }
        .refreshable { await load() }
        .task { await load(first: true) }
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(60))
                if !Task.isCancelled { await load() }
            }
        }
        .fullScreenCover(isPresented: $tradingView) { TradingViewScreen(coin: coin) }
        .sheet(isPresented: $news) { CoinNewsView(coin: coin) }
        .sheet(item: $ticket) { t in
            TicketView(draft: t) { Task { await load() } }
        }
        .sheet(item: $draft) { d in
            AlertEditor(draft: d) {
                picked = nil
                Task { await load() }
            }
        }
    }

    /// Above the chart, so they are there for new listings too, which have no Price Action chart yet.
    private var tradingViewButtons: some View {
        HStack(spacing: 12) {
            wide("TradingView chart", "arrow.up.left.and.arrow.down.right") { tradingView = true }
            wide("News", "newspaper") { news = true }.frame(maxWidth: 130)
        }
    }

    private func wide(_ title: String, _ icon: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack {
                Text(title).font(.subheadline.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.8)
                Spacer()
                Image(systemName: icon).font(.subheadline)
            }
            .padding(.horizontal, 14).padding(.vertical, 12)
            .background(Ink.panel, in: RoundedRectangle(cornerRadius: 12)).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func paperButtons(_ chart: ChartData) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                paperButton("Paper buy", Ink.up) { ticket = draftTicket(.LONG, chart) }
                paperButton("Paper sell", Ink.down) { ticket = draftTicket(.SHORT, chart) }
            }
            Text("Practice only. No real order is placed.").font(.caption).foregroundStyle(Ink.dim)
        }
    }

    private func paperButton(_ title: String, _ color: Color, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title).font(.headline).frame(maxWidth: .infinity).padding(.vertical, 13)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(color, lineWidth: 1.5))
                .foregroundStyle(color).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    /// The setup on screen fills the ticket when it points the same way.
    private func draftTicket(_ s: TradeSide, _ chart: ChartData) -> TicketDraft {
        var t = TicketDraft(coin: coin, side: s, chart: chart, price: quote?.lastPrice ?? chart.candles.last?.c)
        let long = side == .bull || side == .zlong
        if long == (s == .LONG), let p = plan(side, chart), p.status != "BLOCKED" {
            t.stop = p.stop
            t.target = p.tp
            let zone = side == .zlong || side == .zshort
            if let e = p.entry, zone ? p.order == "limit" : p.status == "WAITING" { t.limit = e }
        }
        return t
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Text(quote.map { Fmt.price($0.lastPrice) } ?? "—").font(.system(.largeTitle, weight: .bold)).monospacedDigit()
            if let q = quote { Text(Fmt.pct(q.changePct)).font(.headline).foregroundStyle(Ink.change(q.changePct)).monospacedDigit() }
            Spacer()
            Text(coin.market == "futures" ? "Futures" : "Spot").font(.subheadline).foregroundStyle(Ink.dim)
        }
    }

    @ViewBuilder private func chartBlock(_ chart: ChartData) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            PriceChart(chart: chart, bars: bars, lines: lines(chart), area: plan(side, chart)?.area,
                       profile: showVolume ? liquidity?.profile : nil, stops: showStops ? liquidity?.stops ?? [] : [], picked: $picked)
                .frame(height: width == .regular ? 460 : 320)
            if let p = picked {
                HStack {
                    Button { newAlert(at: p) } label: {
                        Text("Set alert at \(Fmt.price(p))").font(.subheadline.weight(.semibold)).padding(.horizontal, 14).padding(.vertical, 10)
                            .background(Ink.alert, in: Capsule()).foregroundStyle(Ink.bg)
                    }
                    .buttonStyle(.plain)
                    Button("Cancel") { picked = nil }.font(.subheadline).foregroundStyle(Ink.dim).padding(.leading, 6)
                }
            } else {
                HStack {
                    Text("4H candles. Tap the chart to set an alert.").font(.caption).foregroundStyle(Ink.dim)
                    Spacer()
                    Picker("Range", selection: $bars) {
                        Text("10 days").tag(60)
                        Text("20 days").tag(120)
                    }
                    .pickerStyle(.segmented).frame(width: 160)
                }
            }
        }
    }

    private func sidePicker(_ chart: ChartData) -> some View {
        Picker("Setup", selection: $side) {
            ForEach(sides(chart)) { Text($0.title).tag($0) }
        }
        .pickerStyle(.segmented)
    }

    private func trends(_ chart: ChartData) -> some View {
        HStack(spacing: 24) {
            fact("Daily trend", trendText(chart.dailyState))
            fact("4H trend", trendText(chart.h4State))
            Spacer()
        }
    }

    private func fact(_ k: String, _ v: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(k).font(.caption).foregroundStyle(Ink.dim)
            Text(v).font(.subheadline.weight(.semibold))
        }
    }

    // MARK: Data

    private func plan(_ s: SideKey, _ c: ChartData) -> Plan? {
        switch s {
        case .bull: return c.scenarios.bull
        case .bear: return c.scenarios.bear
        case .zlong: return c.zoneTrades?.zlong
        case .zshort: return c.zoneTrades?.zshort
        }
    }

    private func sides(_ c: ChartData) -> [SideKey] {
        SideKey.allCases.filter { ($0 == .bull || $0 == .bear) || (plan($0, c)?.status ?? "NONE") != "NONE" }
    }

    /// Same choice as the dashboard: a live setup, a zone trade that is ready, then the lead side.
    private func defaultSide(_ c: ChartData) -> SideKey {
        let live = ["ACTIVE", "ARMED"]
        let lead = c.scenarios.lead.flatMap(SideKey.init(rawValue:))
        if let lead, let p = plan(lead, c), live.contains(p.status) { return lead }
        if let best = c.zoneTrades?.best.flatMap(SideKey.init(rawValue:)), plan(best, c)?.status == "AT_ZONE" { return best }
        if let lead { return lead }
        if c.scenarios.bull.status == "NO_TRADE" { return .bull }
        if c.scenarios.bear.status == "NO_TRADE" { return .bear }
        return .bull
    }

    private func lines(_ c: ChartData) -> [PriceChart.Line] {
        var out: [PriceChart.Line] = []
        if let p = plan(side, c) {
            let fails = p.status == "NO_TRADE"
            let fade = fails ? 0.5 : 1.0, tail = fails ? " (fails)" : ""
            let useTrigger = (p.status == "ARMED" || fails) && p.trigger != nil
            if p.status == "BLOCKED" {
                if let f = p.flipLevel { out.append(.init(price: f, label: "Flip", color: .white.opacity(0.8), dash: [6, 3])) }
            } else {
                if let e = useTrigger ? p.trigger : p.entry {
                    let word = useTrigger ? "Trigger" : p.status == "WAITING" ? "Entry est." : "Entry"
                    out.append(.init(price: e, label: word + tail, color: .white.opacity(fade), dash: [5, 4]))
                }
                if let s = p.stop { out.append(.init(price: s, label: "Stop" + tail, color: Ink.down.opacity(fade))) }
                if let t = p.tp { out.append(.init(price: t, label: "Target" + tail, color: Ink.up.opacity(fade))) }
            }
        }
        for t in trades {
            let tone = Color.white.opacity(0.75)
            if let e = t.entry ?? t.limitPrice { out.append(.init(price: e, label: t.status == "open" ? "Paper entry" : "Paper limit", color: tone)) }
            out.append(.init(price: t.stop, label: "Paper stop" + money(t.pnlAtStop), color: Ink.down))
            out.append(.init(price: t.tp, label: "Paper target" + money(t.pnlAtTarget), color: Ink.up))
        }
        for a in alerts { out.append(.init(price: a.targetPrice, label: "Alert", color: Ink.alert, dash: [2, 3])) }
        return out
    }

    private func money(_ v: Double?) -> String { v.map { " " + Fmt.usd($0) } ?? "" }

    private func newAlert(at price: Double?) {
        draft = AlertDraft(coin: coin.ticker, market: coin.market, target: price, last: quote?.lastPrice)
    }

    private func load(first: Bool = false) async {
        async let q = try? API.quotes([coin.symbol], market: coin.market)
        async let a = try? API.alerts()
        async let lq = try? API.liquidity(coin.symbol, market: coin.market)
        async let pt = try? API.paperTrades(["status": "open,pending", "live": "0", "symbol": coin.symbol])
        do {
            let r = try await API.coin(coin.symbol, market: coin.market)
            data = r
            error = nil
            if first, let c = r.chart { side = defaultSide(c) }
            if let c = r.chart, !sides(c).contains(side) { side = defaultSide(c) }
        } catch { if let t = session.text(for: error), data == nil { self.error = t } }
        if let new = await q?[coin.symbol] { quote = new }
        if let new = await lq, new.status == "ok" { liquidity = new }
        if let list = await pt { trades = list.filter { $0.symbol == coin.symbol && $0.market == coin.market && $0.isActive } }
        if first, let s = openTicket, let c = data?.chart { ticket = draftTicket(s, c) }
        if let list = await a {
            alerts = list.filter { $0.isActive && $0.symbol == coin.symbol && ($0.market ?? "spot") == coin.market }
        }
    }
}

struct PlanCard: View {
    var side: SideKey
    var plan: Plan

    var body: some View {
        let label = SetupLabel.label(side.rawValue, status: plan.status, distance: plan.distancePct, R: plan.R)
        VStack(alignment: .leading, spacing: 12) {
            Text(label.text).font(.headline).foregroundStyle(label.live ? label.color : .white)
            if let n = sentence(plan.note) { Text(n).font(.subheadline).foregroundStyle(Ink.dim) }
            if plan.status == "NO_TRADE" || (plan.status == "WAITING" && plan.viable == false), let r = sentence(plan.reason) {
                Text(r).font(.subheadline).foregroundStyle(Ink.down)
            }
            if !rows.isEmpty {
                VStack(spacing: 0) {
                    ForEach(rows, id: \.0) { r in
                        HStack(alignment: .firstTextBaseline) {
                            Text(r.0).foregroundStyle(Ink.dim)
                            Spacer()
                            VStack(alignment: .trailing, spacing: 1) {
                                Text(r.1).fontWeight(.semibold).monospacedDigit()
                                if let s = r.2 { Text(s).font(.caption).foregroundStyle(Ink.dim) }
                            }
                        }
                        .font(.subheadline).padding(.vertical, 8)
                        if r.0 != rows.last?.0 { Divider().overlay(Ink.line) }
                    }
                }
            }
        }
        .padding(16).frame(maxWidth: .infinity, alignment: .leading)
        .background(Ink.panel, in: RoundedRectangle(cornerRadius: 16))
    }

    private var rows: [(String, String, String?)] {
        var out: [(String, String, String?)] = []
        if plan.status == "BLOCKED" {
            if let f = plan.flipLevel {
                let away = plan.price.map { Fmt.pct((f - $0) / $0 * 100, 1) + " from price" }
                out.append(("Flip level", Fmt.price(f), away))
            }
            return out
        }
        if let a = plan.area { out.append(("Area", "\(Fmt.price(a.lo)) – \(Fmt.price(a.hi))", a.source)) }
        if plan.status == "ARMED" || plan.status == "NO_TRADE", let t = plan.trigger { out.append(("Trigger", Fmt.price(t), nil)) }
        else if let e = plan.entry { out.append((plan.status == "WAITING" ? "Entry (estimate)" : "Entry", Fmt.price(e), nil)) }
        if let s = plan.stop { out.append(("Stop", Fmt.price(s), plan.stopPct.map { Fmt.plain($0) + "% risk" })) }
        if let t = plan.tp { out.append(("Target", Fmt.price(t), plan.tpSource)) }
        if let r = plan.R { out.append(("Reward", Fmt.plain(r) + "R", plan.viable == true ? "passes your rules" : "fails your rules")) }
        return out
    }

    private func sentence(_ s: String?) -> String? {
        guard let s, !s.isEmpty else { return nil }
        return s.prefix(1).uppercased() + s.dropFirst() + (s.hasSuffix(".") ? "" : ".")
    }
}

/// The same figures as on the chart, in words, with a switch for each.
struct MoneyCard: View {
    var liquidity: Liquidity
    @Binding var volume: Bool
    @Binding var stops: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Where the money sits").font(.headline)
            if let p = liquidity.profile {
                Toggle(isOn: $volume) { title("Volume by price", "The last 20 days, estimated from 1h candles") }
                row("Most traded price", Fmt.price(p.poc))
                row("70% of trading", "\(Fmt.price(p.valueLow)) – \(Fmt.price(p.valueHigh))")
            }
            if let s = liquidity.stops {
                if liquidity.profile != nil { Divider().overlay(Ink.line) }
                Toggle(isOn: $stops) { title("Likely stop areas", "Highs and lows price hasn't traded through since") }
                if s.isEmpty { Text("None within 20% of price.").font(.subheadline).foregroundStyle(Ink.dim) }
                ForEach(s.filter { $0.side == "above" }.reversed()) { stop($0) }
                ForEach(s.filter { $0.side == "below" }) { stop($0) }
            }
            Text("Context only, not a reason to enter. Real stop orders aren't public.").font(.caption).foregroundStyle(Ink.dim)
        }
        .tint(Ink.up)
        .padding(16).background(Ink.panel, in: RoundedRectangle(cornerRadius: 16))
    }

    private func title(_ t: String, _ d: String) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(t).font(.subheadline.weight(.semibold))
            Text(d).font(.caption).foregroundStyle(Ink.dim)
        }
    }

    private func stop(_ s: Liquidity.Stops) -> some View {
        row("\(s.side == "above" ? "Above" : "Below") \(Fmt.price(s.price))\(s.daily ? ", Daily" : "")\(s.swings > 1 ? ", \(s.swings) swings" : "")",
            Fmt.pct(s.distancePct, 1))
    }

    private func row(_ k: String, _ v: String) -> some View {
        HStack {
            Text(k).foregroundStyle(Ink.dim)
            Spacer()
            Text(v).fontWeight(.semibold).monospacedDigit()
        }
        .font(.subheadline)
    }
}
