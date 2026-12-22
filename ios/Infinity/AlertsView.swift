import SwiftUI
import WidgetKit

struct AlertDraft: Identifiable {
    let id = UUID()
    var existing: Int?
    var coin = ""
    var market = "spot"
    var target: Double?
    var last: Double?
    var band = 1.0
    var note = ""
    var onTouch = false
    var rearms = false
}

struct AlertsView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.scenePhase) private var phase
    @State private var alerts: [PriceAlert]?
    @State private var error: String?
    @State private var draft: AlertDraft?

    var body: some View {
        NavigationStack {
            List {
                if let error, alerts != nil { Text(error).font(.footnote).foregroundStyle(Ink.down).listRowBackground(Ink.bg) }
                let active = (alerts ?? []).filter(\.isActive).sorted(by: PriceAlert.nearestFirst)
                let done = (alerts ?? []).filter { !$0.isActive }
                if !active.isEmpty { Section("Watching") { ForEach(active) { row($0) } } }
                if !done.isEmpty { Section("Done") { ForEach(done) { row($0) } } }
            }
            .listStyle(.plain).scrollContentBackground(.hidden).background(Ink.bg)
            .overlay {
                if let alerts, alerts.isEmpty {
                    StateView(title: "No alerts yet", detail: "Tap + here, or tap a price on any coin's chart.")
                } else if alerts == nil {
                    if let error { StateView(title: "Alerts didn't load", detail: error) { Task { await load() } } } else { ParadoxLoader() }
                }
            }
            .navigationTitle("Alerts")
            .navigationDestination(for: CoinRef.self) { CoinView(coin: $0) }
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { AccountButton() }
                ToolbarItem(placement: .topBarTrailing) { Button("New alert", systemImage: "plus") { draft = AlertDraft() } }
            }
            .refreshable { await load() }
        }
        .task(id: phase == .active) {
            guard phase == .active else { return }
            while !Task.isCancelled {
                await load()
                try? await Task.sleep(for: .seconds(60))
            }
        }
        .sheet(item: $draft) { d in AlertEditor(draft: d) { Task { await load() } } }
    }

    private func row(_ a: PriceAlert) -> some View {
        NavigationLink(value: CoinRef(symbol: a.symbol, market: a.market ?? "spot")) {
            VStack(alignment: .leading, spacing: 7) {
                HStack(alignment: .firstTextBaseline) {
                    Text(a.ticker).font(.body.weight(.semibold))
                    if a.market == "futures" { Text("Futures").font(.caption).foregroundStyle(Ink.dim) }
                    Spacer()
                    Text(Fmt.price(a.targetPrice)).font(.body.weight(.semibold)).foregroundStyle(a.isActive ? Ink.alert : Ink.dim).monospacedDigit()
                }
                if a.isActive {
                    ApproachTrack(alert: a)
                    HStack {
                        Text(a.lastPrice.map { "Now \(Fmt.price($0))" } ?? "Waiting for a price")
                        Spacer()
                        if let m = a.movePct { Text("\(Fmt.pct(m, 1)) to go") }
                    }
                    .font(.caption).foregroundStyle(Ink.dim).monospacedDigit()
                } else {
                    Text(doneText(a)).font(.caption).foregroundStyle(Ink.dim)
                }
                if let n = a.note, !n.isEmpty { Text(n).font(.caption) }
            }
            .padding(.vertical, 5)
        }
        .listRowBackground(Ink.bg).listRowSeparatorTint(Ink.line)
        .swipeActions {
            Button("Delete", role: .destructive) { remove(a) }
            Button("Edit") { edit(a) }.tint(Color(white: 0.35))
        }
        .contextMenu {
            Button("Edit", systemImage: "pencil") { edit(a) }
            Button("Delete", systemImage: "trash", role: .destructive) { remove(a) }
        }
    }

    private func doneText(_ a: PriceAlert) -> String {
        guard a.status == "triggered" else { return "Cancelled" }
        guard let d = a.triggeredAt.flatMap(Fmt.date) else { return "Triggered" }
        return "Triggered " + d.formatted(.dateTime.day().month(.abbreviated).hour().minute())
    }

    private func edit(_ a: PriceAlert) {
        draft = AlertDraft(existing: a.id, coin: a.ticker, market: a.market ?? "spot", target: a.targetPrice, last: a.lastPrice,
                           band: a.alertPct, note: a.note ?? "", onTouch: a.notifyOnTouch ?? false, rearms: !a.isActive)
    }

    private func remove(_ a: PriceAlert) {
        Task {
            do {
                try await API.deleteAlert(a.id)
                alerts?.removeAll { $0.id == a.id }
                WidgetCenter.shared.reloadAllTimelines()
            } catch { self.error = session.text(for: error) }
        }
    }

    private func load() async {
        do {
            alerts = try await API.alerts()
            error = nil
        } catch { if let t = session.text(for: error) { self.error = t } }
    }
}

struct AlertEditor: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.dismiss) private var dismiss
    var draft: AlertDraft
    var saved: () -> Void

    @State private var coin = ""
    @State private var market = "spot"
    @State private var price = ""
    @State private var band = 1.0
    @State private var note = ""
    @State private var onTouch = false
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                if let error { Text(error).foregroundStyle(Ink.down).listRowBackground(Ink.panel) }
                Section {
                    if draft.existing == nil && draft.coin.isEmpty {
                        TextField("Coin, e.g. BTC", text: $coin).textInputAutocapitalization(.characters).autocorrectionDisabled()
                        Picker("Market", selection: $market) {
                            Text("Spot").tag("spot")
                            Text("Futures").tag("futures")
                        }
                    } else {
                        LabeledContent(coin, value: market == "futures" ? "Futures" : "Spot")
                    }
                    HStack {
                        Text("Price")
                        TextField("0", text: $price).keyboardType(.decimalPad).multilineTextAlignment(.trailing).monospacedDigit()
                    }
                } footer: { if let away { Text(away) } }
                .listRowBackground(Ink.panel)
                Section {
                    Stepper("Tell me within \(Fmt.plain(band))%", value: $band, in: 0.1...20, step: band < 1 ? 0.1 : 0.5)
                    Toggle("Also when it touches the price", isOn: $onTouch).tint(Ink.up)
                    TextField("Note (optional)", text: $note)
                } footer: {
                    Text(draft.rearms ? "Changing the price or the distance starts this alert again. Alerts arrive on Telegram."
                                      : "Alerts arrive on Telegram.")
                }
                .listRowBackground(Ink.panel)
            }
            .scrollContentBackground(.hidden).background(Ink.bg)
            .navigationTitle(draft.existing == nil ? "New alert" : "Edit alert").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save", action: save).disabled(busy || Fmt.parse(price) == nil || coin.trimmingCharacters(in: .whitespaces).isEmpty)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .preferredColorScheme(.dark)
        .onAppear {
            coin = draft.coin
            market = draft.market
            price = draft.target.map { Fmt.price($0) } ?? ""
            band = draft.band
            note = draft.note
            onTouch = draft.onTouch
        }
    }

    private var away: String? {
        guard let t = Fmt.parse(price), let l = draft.last, l > 0 else { return nil }
        return "\(Fmt.pct((t - l) / l * 100)) from the last price, \(Fmt.price(l))"
    }

    private func save() {
        guard var target = Fmt.parse(price) else { return }
        // The field shows a shortened price; keep the exact one if it wasn't touched
        if let t = draft.target, price == Fmt.price(t) { target = t }
        busy = true
        error = nil
        Task {
            do {
                _ = try await API.saveAlert(id: draft.existing, coin: coin.trimmingCharacters(in: .whitespaces).uppercased(),
                                            market: market, target: target, band: (band * 10).rounded() / 10, note: note, onTouch: onTouch)
                WidgetCenter.shared.reloadAllTimelines()
                saved()
                dismiss()
            } catch { self.error = session.text(for: error) }
            busy = false
        }
    }
}
