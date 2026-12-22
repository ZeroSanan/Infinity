import SwiftUI

struct CoinRef: Hashable {
    var symbol: String
    var market: String
    var ticker: String { symbol.hasSuffix("USDT") ? String(symbol.dropLast(4)) : symbol }
}

/// Waiting: a bright piece of the band runs round the loop.
struct ParadoxLoader: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    var body: some View {
        TimelineView(.animation(paused: reduceMotion)) { tl in
            let t = tl.date.timeIntervalSinceReferenceDate / 1.8
            ParadoxMark(details: false, runner: reduceMotion ? 0 : t - floor(t))
        }
        .frame(width: 96)
        .accessibilityElement().accessibilityLabel("Loading")
    }
}

/// Full-area state: loading, a problem with a retry, or nothing to show.
struct StateView: View {
    var title: String
    var detail: String?
    var retry: (() -> Void)?
    var body: some View {
        VStack(spacing: 12) {
            ParadoxMark().frame(width: 120).opacity(0.5)
            Text(title).font(.headline).multilineTextAlignment(.center)
            if let detail { Text(detail).font(.subheadline).foregroundStyle(Ink.dim).multilineTextAlignment(.center) }
            if let retry { Button("Try again", action: retry).buttonStyle(.bordered).padding(.top, 4) }
        }
        .padding(32).frame(maxWidth: .infinity)
    }
}

/// Plain words for a Price Action status.
struct SetupLabel {
    var text: String
    var color: Color
    var live = false

    /// The one line a list row shows: a live setup first, then a zone trade that is ready.
    init?(_ r: SetupRead?) {
        guard let r else { return nil }
        if r.status == "insufficient_history" { self.init(text: "New listing", color: Ink.dim); return }
        guard r.status == "ok" else { return nil }
        let lead = r.lead == "bull" ? r.bull : r.lead == "bear" ? r.bear : nil
        if let lead, let l = r.lead, lead.status == "ACTIVE" || lead.status == "ARMED" { self = Self.side(l, lead); return }
        if let z = r.zone, let s = z.side, z.status == "AT_ZONE" { self = Self.side(s, z); return }
        if let lead, let l = r.lead { self = Self.side(l, lead); return }
        if let z = r.zone, let s = z.side, z.status != "NONE" { self = Self.side(s, z); return }
        self.init(text: "No setup", color: Ink.dim)
    }

    private init(text: String, color: Color, live: Bool = false) {
        self.text = text
        self.color = color
        self.live = live
    }

    private static func side(_ key: String, _ s: SideRead) -> SetupLabel {
        label(key, status: s.status, distance: s.distancePct, R: s.R)
    }

    static func label(_ key: String, status: String, distance: Double?, R: Double?) -> SetupLabel {
        let long = key == "bull" || key == "zlong"
        let name = SideKey(rawValue: key)?.title ?? key
        let tone = long ? Ink.up : Ink.down
        let reward = R.map { " \(Fmt.plain($0))R" } ?? ""
        switch status {
        case "ACTIVE": return SetupLabel(text: "\(name) active\(reward)", color: tone, live: true)
        case "ARMED": return SetupLabel(text: "\(name) armed\(reward)", color: tone, live: true)
        case "AT_ZONE": return SetupLabel(text: "\(name) ready\(reward)", color: tone, live: true)
        case "WAITING":
            return SetupLabel(text: distance.map { "\(name) \(Fmt.plain(abs($0)))% away" } ?? "\(name) waiting", color: Ink.dim)
        case "NO_TRADE": return SetupLabel(text: "\(name): no trade", color: Ink.dim)
        case "BLOCKED": return SetupLabel(text: "\(name) blocked", color: Ink.dim)
        default: return SetupLabel(text: "No setup", color: Ink.dim)
        }
    }

    var view: some View {
        Text(text).font(.caption.weight(live ? .semibold : .regular)).foregroundStyle(color).lineLimit(1)
    }
}

enum SideKey: String, CaseIterable, Identifiable {
    case bull, bear, zlong, zshort
    var id: String { rawValue }
    var title: String {
        switch self {
        case .bull: return "Long"
        case .bear: return "Short"
        case .zlong: return "Zone buy"
        case .zshort: return "Zone sell"
        }
    }
}

func trendText(_ s: String?) -> String {
    guard let s, !s.isEmpty else { return "—" }
    let words = s.lowercased().replacingOccurrences(of: "_", with: " ")
    return words.prefix(1).uppercased() + words.dropFirst()
}

/// Where price sits in its 24-hour range.
struct RangeTrack: View {
    var pos: Double
    var body: some View {
        GeometryReader { g in
            ZStack(alignment: .leading) {
                Capsule().fill(Ink.line).frame(height: 2)
                Circle().fill(.white).frame(width: 6, height: 6).offset(x: (g.size.width - 6) * min(1, max(0, pos / 100)))
            }
            .frame(maxHeight: .infinity)
        }
        .frame(width: 44, height: 8)
        .accessibilityElement().accessibilityLabel("At \(Int(pos)) percent of the 24 hour range")
    }
}

struct AccountButton: View {
    @EnvironmentObject private var session: SessionModel
    var body: some View {
        Menu {
            if let l = session.login { Section("\(l.user) at \(l.server.host ?? "")") { signOut } } else { signOut }
        } label: { Image(systemName: "person.crop.circle").accessibilityLabel("Account") }
    }
    private var signOut: some View {
        Button("Sign out", systemImage: "rectangle.portrait.and.arrow.right", role: .destructive) { session.signOut() }
    }
}
