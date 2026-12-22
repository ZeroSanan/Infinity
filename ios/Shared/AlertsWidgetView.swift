import SwiftUI

/// The widget's face, kept here so the app can also show it.
struct AlertsWidgetView: View {
    enum Size { case small, medium }
    var alerts: [PriceAlert]
    var size: Size
    var message: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                ParadoxMark(details: false).frame(width: 34)
                Spacer()
                if !alerts.isEmpty { Text("\(alerts.count)").font(.caption2.weight(.semibold)).foregroundStyle(Ink.dim) }
            }
            Spacer(minLength: 6)
            if let first = alerts.first {
                if size == .small { small(first) } else { medium }
            } else {
                Text(message ?? "No active alerts").font(.footnote).foregroundStyle(Ink.dim)
                Spacer(minLength: 0)
            }
        }
        .foregroundStyle(.white)
    }

    private func small(_ a: PriceAlert) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(a.ticker).font(.headline)
            Text(a.movePct.map { Fmt.pct($0, 1) } ?? "—")
                .font(.system(size: 30, weight: .bold)).monospacedDigit()
                .minimumScaleFactor(0.6).lineLimit(1)
            Text("to \(Fmt.price(a.targetPrice))").font(.caption).foregroundStyle(Ink.alert)
            ApproachTrack(alert: a).padding(.top, 5)
        }
    }

    private var medium: some View {
        VStack(spacing: 9) {
            ForEach(alerts.prefix(3)) { a in
                HStack(spacing: 10) {
                    Text(a.ticker).font(.subheadline.weight(.semibold)).frame(width: 54, alignment: .leading).lineLimit(1).minimumScaleFactor(0.7)
                    ApproachTrack(alert: a)
                    Text(Fmt.price(a.targetPrice)).font(.caption).foregroundStyle(Ink.alert).frame(width: 66, alignment: .trailing).lineLimit(1).minimumScaleFactor(0.7)
                    Text(a.movePct.map { Fmt.pct($0, 1) } ?? "—").font(.subheadline.weight(.semibold)).monospacedDigit()
                        .frame(width: 58, alignment: .trailing).lineLimit(1).minimumScaleFactor(0.7)
                }
            }
        }
    }
}

/// How close price is to an alert: full = there, empty = 10 % or more away.
struct ApproachTrack: View {
    var alert: PriceAlert
    var body: some View {
        let near = 1 - min(10, abs(alert.movePct ?? 10)) / 10
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(0.16))
                Capsule().fill(Color.white).frame(width: max(4, g.size.width * near))
            }
        }
        .frame(height: 4)
        .accessibilityHidden(true)
    }
}
