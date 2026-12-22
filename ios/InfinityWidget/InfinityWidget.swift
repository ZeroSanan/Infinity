import SwiftUI
import WidgetKit

struct AlertsEntry: TimelineEntry {
    var date: Date
    var alerts: [PriceAlert]
    var message: String?
}

struct AlertsProvider: TimelineProvider {
    func placeholder(in context: Context) -> AlertsEntry { Self.sample }

    func getSnapshot(in context: Context, completion: @escaping (AlertsEntry) -> Void) {
        if context.isPreview && Vault.login == nil { return completion(Self.sample) }
        Task { completion(await Self.load()) }
    }

    func getTimeline(in context: Context, completion: @escaping (Timeline<AlertsEntry>) -> Void) {
        Task {
            // iOS decides the real pace; about every 15–30 minutes in practice
            completion(Timeline(entries: [await Self.load()], policy: .after(Date().addingTimeInterval(15 * 60))))
        }
    }

    static func load() async -> AlertsEntry {
        do {
            let active = try await API.alerts().filter(\.isActive).sorted(by: PriceAlert.nearestFirst)
            Vault.alertsCache = try? JSONEncoder().encode(active)
            return AlertsEntry(date: Date(), alerts: active)
        } catch APIError.signedOut {
            return AlertsEntry(date: Date(), alerts: [], message: "Open Infinity to sign in")
        } catch {
            let old = Vault.alertsCache.flatMap { try? JSONDecoder().decode([PriceAlert].self, from: $0) }
            return AlertsEntry(date: Date(), alerts: old ?? [], message: "Can't reach the server")
        }
    }

    static let sample = AlertsEntry(date: Date(), alerts: [
        PriceAlert(id: 1, coin: "BTC", targetPrice: 72000, alertPct: 1, status: "active", lastPrice: 71240),
        PriceAlert(id: 2, coin: "ZEC", targetPrice: 430, alertPct: 1, status: "active", lastPrice: 412),
        PriceAlert(id: 3, coin: "SOL", targetPrice: 139.5, alertPct: 1, status: "active", lastPrice: 148),
    ])
}

struct AlertsWidgetFace: View {
    @Environment(\.widgetFamily) private var family
    var entry: AlertsEntry

    var body: some View {
        switch family {
        case .accessoryInline:
            if let a = entry.alerts.first { Text("\(a.ticker) \(a.movePct.map { Fmt.pct($0, 1) } ?? "") to \(Fmt.price(a.targetPrice))") }
            else { Text(entry.message ?? "No active alerts") }
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 2) {
                if entry.alerts.isEmpty { Text(entry.message ?? "No active alerts") }
                ForEach(entry.alerts.prefix(3)) { a in
                    HStack {
                        Text(a.ticker).fontWeight(.semibold)
                        Text(Fmt.price(a.targetPrice)).foregroundStyle(.secondary)
                        Spacer()
                        Text(a.movePct.map { Fmt.pct($0, 1) } ?? "—").monospacedDigit()
                    }
                    .font(.caption)
                }
            }
        case .systemMedium:
            AlertsWidgetView(alerts: entry.alerts, size: .medium, message: entry.message)
        default:
            AlertsWidgetView(alerts: entry.alerts, size: .small, message: entry.message)
        }
    }
}

@main
struct InfinityWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "alerts", provider: AlertsProvider()) { entry in
            AlertsWidgetFace(entry: entry)
                .containerBackground(for: .widget) { Ink.bg }
                .widgetURL(URL(string: "infinity://alerts"))
        }
        .configurationDisplayName("Price alerts")
        .description("Your alerts nearest to price.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular, .accessoryInline])
    }
}
