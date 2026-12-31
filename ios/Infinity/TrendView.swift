import SwiftUI

/// The model's structure state in plain words.
enum Trend {
    case up, turningUp, range, turningDown, down

    init?(_ state: String?) {
        switch state {
        case "BULL": self = .up
        case "BULL_PENDING": self = .turningUp
        case "RANGE": self = .range
        case "BEAR_PENDING": self = .turningDown
        case "BEAR": self = .down
        default: return nil
        }
    }

    var title: String {
        switch self {
        case .up: return "Up"
        case .turningUp: return "Turning up"
        case .range: return "No trend"
        case .turningDown: return "Turning down"
        case .down: return "Down"
        }
    }

    var color: Color {
        switch self {
        case .up, .turningUp: return Ink.up
        case .down, .turningDown: return Ink.down
        case .range: return Ink.dim
        }
    }
}

/// The trend drawn as price would draw it: steps up, steps down, a turn, or a flat wave.
/// In a turn, only the new leg is coloured: it isn't confirmed yet.
struct TrendGlyph: View {
    var trend: Trend
    var width: CGFloat = 2.5

    var body: some View {
        Canvas { ctx, size in
            let box = CGRect(origin: .zero, size: size).insetBy(dx: width * 1.6, dy: width * 1.6)
            let flip = trend == .down || trend == .turningDown
            func at(_ p: (CGFloat, CGFloat)) -> CGPoint {
                CGPoint(x: box.minX + p.0 * box.width, y: box.minY + (flip ? 1 - p.1 : p.1) * box.height)
            }
            func line(_ pts: [(CGFloat, CGFloat)]) -> Path {
                var path = Path()
                for (i, p) in pts.enumerated() {
                    if i == 0 { path.move(to: at(p)) } else { path.addLine(to: at(p)) }
                }
                return path
            }
            let style = StrokeStyle(lineWidth: width, lineCap: .round, lineJoin: .round)
            var end: [(CGFloat, CGFloat)] = []
            switch trend {
            case .up, .down:
                let p: [(CGFloat, CGFloat)] = [(0, 1), (0.28, 0.52), (0.42, 0.74), (0.68, 0.26), (0.80, 0.44), (1, 0)]
                ctx.stroke(line(p), with: .color(trend.color), style: style)
                end = Array(p.suffix(2))
            case .turningUp, .turningDown:
                let old: [(CGFloat, CGFloat)] = [(0, 0.12), (0.22, 0.62), (0.33, 0.42), (0.55, 1)]
                let new: [(CGFloat, CGFloat)] = [(0.55, 1), (1, 0.15)]
                ctx.stroke(line(old), with: .color(Ink.dim.opacity(0.7)), style: style)
                ctx.stroke(line(new), with: .color(trend.color), style: style)
                end = new
            case .range:
                ctx.stroke(line([(0, 0.5), (0.14, 0.2), (0.38, 0.8), (0.62, 0.2), (0.86, 0.8), (1, 0.5)]),
                           with: .color(Ink.dim), style: style)
            }
            if end.count == 2 {
                let a = at(end[0]), b = at(end[1])
                let angle = atan2(b.y - a.y, b.x - a.x), reach = width * 3.2
                var head = Path()
                for (i, turn) in [CGFloat.pi * 0.80, -CGFloat.pi * 0.80].enumerated() {
                    let q = CGPoint(x: b.x + cos(angle + turn) * reach, y: b.y + sin(angle + turn) * reach)
                    if i == 0 {
                        head.move(to: q)
                        head.addLine(to: b)
                    } else { head.addLine(to: q) }
                }
                ctx.stroke(head, with: .color(trend.color), style: style)
            }
        }
        .accessibilityHidden(true)
    }
}

/// Daily and 4H side by side, with what the pair means under your rules.
struct TrendPanel: View {
    var daily: Trend?
    var h4: Trend?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 12) {
                tile("Daily", daily)
                tile("4H", h4)
            }
            if let text { Text(text).font(.subheadline).foregroundStyle(Ink.dim) }
        }
    }

    private func tile(_ name: String, _ t: Trend?) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(name).font(.caption).foregroundStyle(Ink.dim)
            if let t {
                TrendGlyph(trend: t).frame(height: 42)
                Text(t.title).font(.headline).foregroundStyle(t == .range ? .white : t.color).lineLimit(1).minimumScaleFactor(0.8)
            } else {
                Text("Not known").font(.headline).foregroundStyle(Ink.dim)
            }
        }
        .padding(14).frame(maxWidth: .infinity, alignment: .leading)
        .background(Ink.panel, in: RoundedRectangle(cornerRadius: 14))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(name) trend: \(t?.title ?? "not known")")
    }

    /// Rule 1: the Daily trend alone decides which side is allowed.
    private var text: String? {
        switch daily {
        case .up:
            switch h4 {
            case .up: return "Both up. Only longs fit your rules."
            case .down, .turningDown: return "A pullback inside an uptrend. Only longs fit your rules."
            default: return "The Daily trend is up. Only longs fit your rules."
            }
        case .down:
            switch h4 {
            case .down: return "Both down. Only shorts fit your rules."
            case .up, .turningUp: return "A bounce inside a downtrend. Only shorts fit your rules."
            default: return "The Daily trend is down. Only shorts fit your rules."
            }
        case .turningUp, .turningDown: return "The Daily turn isn't confirmed yet, so your rules say wait."
        case .range: return "The Daily has no trend, so your rules say wait."
        case nil: return nil
        }
    }
}
