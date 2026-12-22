import SwiftUI

struct TicketDraft: Identifiable {
    let id = UUID()
    var coin: CoinRef
    var side: TradeSide
    var chart: ChartData
    var price: Double?
    var limit: Double?
    var stop: Double?
    var target: Double?
}

/// Practice order. The server sizes it and checks the risk rules; nothing reaches an exchange.
struct TicketView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.dismiss) private var dismiss
    var draft: TicketDraft
    var placed: () -> Void

    private enum Slot: String, CaseIterable { case entry = "Entry", stop = "Stop", target = "Target" }

    @State private var isLimit = false
    @State private var entry = ""
    @State private var stop = ""
    @State private var target = ""
    @State private var risk = 20.0
    @State private var customRisk = ""
    @State private var note = ""
    @State private var slot: Slot = .stop
    @State private var preview: PaperPreview?
    @State private var error: String?
    @State private var busy = false

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    PriceChart(chart: draft.chart, bars: 60, lines: lines, area: nil, picked: chartTap)
                        .frame(height: 230).listRowInsets(EdgeInsets(top: 8, leading: 8, bottom: 8, trailing: 8))
                    Picker("Tap the chart to set", selection: $slot) {
                        ForEach(Slot.allCases.filter { isLimit || $0 != .entry }, id: \.self) { Text($0.rawValue).tag($0) }
                    }
                } footer: { Text("Practice only. No real order is placed.") }
                .listRowBackground(Ink.panel)

                Section {
                    Picker("Order", selection: $isLimit) {
                        Text("Market").tag(false)
                        Text("Limit").tag(true)
                    }
                    .pickerStyle(.segmented)
                    if isLimit { PriceField(label: "Limit entry", text: $entry) }
                    else { LabeledContent("Entry", value: (preview?.price ?? draft.price).map { "Now, about \(Fmt.price($0))" } ?? "Now") }
                    PriceField(label: "Stop", text: $stop)
                    PriceField(label: "Target", text: $target)
                }
                .listRowBackground(Ink.panel)

                Section {
                    Picker("Risk", selection: $risk) {
                        Text("$20").tag(20.0)
                        Text("$10").tag(10.0)
                        Text("Other").tag(0.0)
                    }
                    .pickerStyle(.segmented)
                    if risk == 0 {
                        HStack {
                            Text("Risk in dollars")
                            TextField("20", text: $customRisk).keyboardType(.decimalPad).multilineTextAlignment(.trailing)
                        }
                    }
                    TextField("Note (optional)", text: $note)
                }
                .listRowBackground(Ink.panel)

                Section { numbers }.listRowBackground(Ink.panel)
            }
            .scrollContentBackground(.hidden).background(Ink.bg)
            .scrollDismissesKeyboard(.interactively)
            .navigationTitle("Paper \(draft.side == .LONG ? "buy" : "sell") \(draft.coin.ticker)").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button(busy ? "Placing…" : "Place", action: place).disabled(busy || preview == nil) }
            }
        }
        .preferredColorScheme(.dark)
        .interactiveDismissDisabled(busy)
        .onAppear(perform: fill)
        .onChange(of: isLimit) {
            if isLimit && entry.isEmpty { entry = draft.price.map(Fmt.price) ?? "" }
            slot = isLimit ? .entry : .stop
        }
        .task(id: key) { await check() }
    }

    @ViewBuilder private var numbers: some View {
        if let error {
            Text(error).font(.subheadline).foregroundStyle(Ink.down)
        } else if let p = preview {
            LabeledContent("Position", value: "$\(Fmt.plain(p.positionUsd ?? 0, 0)), \(Fmt.plain(p.leverage ?? 1, 0))x")
            LabeledContent("At the stop", value: "\(Fmt.usd(p.pnlAtStop ?? 0)) (\(Fmt.plain(p.stopPct ?? 0, 2))%)")
            LabeledContent("At the target", value: "\(Fmt.usd(p.pnlAtTp ?? 0)) (\(Fmt.plain(p.tpPct ?? 0, 2))%)")
            LabeledContent("Reward", value: "\(Fmt.plain(p.rr ?? 0, 2))R")
            if isLimit {
                Text(p.fillsNow == true ? "Price is already past this limit, so it fills now." : "Waits as a limit order until price gets there.")
                    .font(.footnote).foregroundStyle(Ink.dim)
            }
            if let w = p.warnings, !w.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    Text("Breaks your risk rules").font(.subheadline.weight(.semibold)).foregroundStyle(Ink.alert)
                    ForEach(w, id: \.self) { Text(Fmt.sentence($0)).font(.subheadline) }
                }
            } else {
                Text("Within your risk rules").font(.subheadline.weight(.semibold)).foregroundStyle(Ink.up)
            }
        } else {
            Text(order == nil ? "Set a stop and a target to see the numbers." : "Working out the numbers…").font(.subheadline).foregroundStyle(Ink.dim)
        }
    }

    private var chartTap: Binding<Double?> {
        Binding(get: { nil }, set: { v in
            guard let v else { return }
            switch slot {
            case .entry: entry = Fmt.price(v)
            case .stop:
                stop = Fmt.price(v)
                if target.isEmpty { slot = .target }
            case .target: target = Fmt.price(v)
            }
        })
    }

    private var lines: [PriceChart.Line] {
        var out: [PriceChart.Line] = []
        if isLimit, let e = Fmt.parse(entry) { out.append(.init(price: e, label: "Entry", color: .white, dash: [5, 4])) }
        if let s = Fmt.parse(stop) { out.append(.init(price: s, label: "Stop", color: Ink.down)) }
        if let t = Fmt.parse(target) { out.append(.init(price: t, label: "Target", color: Ink.up)) }
        return out
    }

    /// The order as the server takes it; nil while something is missing.
    private var order: [String: Any]? {
        guard let s = Fmt.parse(stop), let t = Fmt.parse(target) else { return nil }
        guard let r = risk == 0 ? Fmt.parse(customRisk) : risk else { return nil }
        var o: [String: Any] = ["symbol": draft.coin.symbol, "market": draft.coin.market, "side": draft.side.rawValue,
                                "order_type": isLimit ? "limit" : "market", "stop": s, "tp": t, "risk_usd": r]
        if isLimit {
            guard let e = Fmt.parse(entry) else { return nil }
            o["entry"] = e
        }
        return o
    }

    private var key: String { [isLimit ? "l" : "m", entry, stop, target, "\(risk)", customRisk].joined(separator: "|") }

    private func fill() {
        guard stop.isEmpty && target.isEmpty else { return }
        if let l = draft.limit {
            entry = Fmt.price(l)
            isLimit = true
        }
        stop = draft.stop.map(Fmt.price) ?? ""
        target = draft.target.map(Fmt.price) ?? ""
        if draft.coin.symbol == "ZECUSDT" { risk = 10 }      // the ZEC limit in the risk rules
    }

    private func check() async {
        preview = nil
        error = nil
        guard let o = order else { return }
        try? await Task.sleep(for: .milliseconds(400))      // wait for typing to pause
        guard !Task.isCancelled else { return }
        do {
            let p = try await API.paperPreview(o)
            guard !Task.isCancelled else { return }
            if p.ok { preview = p } else { error = sentence(p.error) }
        } catch { if !Task.isCancelled { self.error = session.text(for: error) } }
    }

    private func sentence(_ s: String?) -> String {
        guard let s, !s.isEmpty else { return "These numbers don't work together." }
        return Fmt.sentence(s)
    }

    private func place() {
        guard var o = order, !busy else { return }
        let n = note.trimmingCharacters(in: .whitespacesAndNewlines)
        if !n.isEmpty { o["note"] = n }
        busy = true
        Task {
            do {
                try await API.paperPlace(o)
                placed()
                dismiss()
            } catch { self.error = session.text(for: error) }
            busy = false
        }
    }
}
