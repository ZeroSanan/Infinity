import SwiftUI

/// Candles in the logo's line work: rising ones outlined, falling ones filled.
struct PriceChart: View {
    struct Line: Identifiable {
        var id: String { label + "\(price)" }
        var price: Double
        var label: String
        var color: Color
        var dash: [CGFloat] = []
    }
    var chart: ChartData
    var bars: Int
    var lines: [Line]
    var area: Plan.Area?
    var profile: Liquidity.Profile? = nil
    var stops: [Liquidity.Stops] = []
    @Binding var picked: Double?

    private let axis: CGFloat = 62
    private let foot: CGFloat = 20
    private let ahead: CGFloat = 5      // empty bars after the last candle

    private var shown: ArraySlice<Candle> { chart.candles.suffix(bars) }

    /// Candles set the scale. Plan lines may stretch it, but only so far that candles stay readable.
    private var bounds: (lo: Double, hi: Double) {
        let cLo = shown.map(\.l).min() ?? 0, cHi = shown.map(\.h).max() ?? 1
        let room = max(cHi - cLo, cHi * 0.001) * 0.45
        var lo = cLo, hi = cHi
        for p in lines.map(\.price) + [picked].compactMap({ $0 }) {
            if p < lo { lo = max(p, cLo - room) }
            if p > hi { hi = min(p, cHi + room) }
        }
        let pad = (hi - lo) * 0.05
        return (lo - pad, hi + pad)
    }

    var body: some View {
        GeometryReader { geo in
            let b = bounds, plotH = geo.size.height - foot
            Canvas { ctx, size in draw(ctx, size, b.lo, b.hi) }
                .contentShape(Rectangle())
                .onTapGesture(coordinateSpace: .local) { p in
                    guard p.y < plotH else { return }
                    picked = rounded(b.hi - (b.hi - b.lo) * Double(p.y / plotH))
                }
        }
        .accessibilityElement()
        .accessibilityLabel("Price chart, 4 hour candles. Last price \(Fmt.price(chart.candles.last?.c ?? 0)).")
    }

    /// Four significant digits or so: nobody means 71,238.4471.
    private func rounded(_ v: Double) -> Double {
        guard v > 0 else { return v }
        let step = pow(10, floor(log10(v)) - 3)
        return (v / step).rounded() * step
    }

    private func draw(_ ctx: GraphicsContext, _ size: CGSize, _ lo: Double, _ hi: Double) {
        let plotW = size.width - axis, plotH = size.height - foot
        let cs = Array(shown)
        guard let first = cs.first, let last = cs.last, hi > lo else { return }
        let step = plotW / (CGFloat(cs.count) + ahead)
        func y(_ p: Double) -> CGFloat { CGFloat((hi - p) / (hi - lo)) * plotH }
        func x(_ t: Double) -> CGFloat { (CGFloat((t - first.t) / 14_400_000) + 0.5) * step }

        var plot = ctx
        plot.clip(to: Path(CGRect(x: 0, y: 0, width: plotW, height: plotH)))

        for i in 1..<4 {
            let gy = plotH * CGFloat(i) / 4
            ctx.stroke(Path { $0.move(to: CGPoint(x: 0, y: gy)); $0.addLine(to: CGPoint(x: plotW, y: gy)) },
                       with: .color(.white.opacity(0.06)), lineWidth: 1)
            let p = hi - (hi - lo) * Double(i) / 4
            ctx.draw(Text(Fmt.price(p)).font(.caption2).foregroundColor(Ink.dim), at: CGPoint(x: plotW + 6, y: gy), anchor: .leading)
        }

        // Volume by price: bars from the left edge, the busiest price brighter
        if let v = profile, let most = v.volumes.max(), most > 0 {
            for (i, q) in v.volumes.enumerated() where q > 0 {
                let from = v.low + Double(i) * v.step
                let top = y(from + v.step), h = max(1, y(from) - top - 1)
                let busiest = v.poc >= from && v.poc < from + v.step
                plot.fill(Path(CGRect(x: 0, y: top, width: plotW * 0.30 * CGFloat(q / most), height: h)),
                          with: .color(.white.opacity(busiest ? 0.34 : 0.12)))
            }
        }

        for z in chart.zones where z.tf == "4H" {
            let x0 = max(0, x(z.t)), top = y(z.hi)
            let r = CGRect(x: x0, y: top, width: max(0, plotW - x0), height: max(2, y(z.lo) - top))
            let col = z.kind == "demand" ? Ink.up : Ink.down
            plot.fill(Path(r), with: .color(col.opacity((z.touches ?? 0) == 0 ? 0.20 : 0.09)))
        }
        if let area {
            let r = CGRect(x: -2, y: y(area.hi), width: plotW + 4, height: max(2, y(area.lo) - y(area.hi)))
            plot.stroke(Path(r), with: .color(.white.opacity(0.35)), style: StrokeStyle(lineWidth: 1, dash: [2, 3]))
        }

        let w = max(1.5, step * 0.62)
        for (i, c) in cs.enumerated() {
            let cx = (CGFloat(i) + 0.5) * step
            let top = y(max(c.o, c.c)), bottom = y(min(c.o, c.c))
            let body = CGRect(x: cx - w / 2, y: top, width: w, height: max(1, bottom - top))
            let up = c.c >= c.o
            let tone = Color.white.opacity(up ? 1 : 0.5)
            var wick = Path()
            wick.move(to: CGPoint(x: cx, y: y(c.h)))
            wick.addLine(to: CGPoint(x: cx, y: top))
            wick.move(to: CGPoint(x: cx, y: bottom))
            wick.addLine(to: CGPoint(x: cx, y: y(c.l)))
            plot.stroke(wick, with: .color(tone), lineWidth: 1)
            if up && w > 3 { plot.stroke(Path(body.insetBy(dx: 0.5, dy: 0)), with: .color(tone), lineWidth: 1) }
            else { plot.fill(Path(body), with: .color(tone)) }
        }

        // Dates: one label about every 90 points
        let every = max(1, Int(90 / step))
        for i in stride(from: every / 2, to: cs.count, by: every) {
            let d = Date(timeIntervalSince1970: cs[i].t / 1000)
            ctx.draw(Text(d.formatted(.dateTime.day().month(.abbreviated))).font(.caption2).foregroundColor(Ink.dim),
                     at: CGPoint(x: (CGFloat(i) + 0.5) * step, y: plotH + foot / 2 + 2))
        }

        // Likely stop areas: short dotted lines beyond which stops tend to sit
        for s in stops where s.price > lo && s.price < hi {
            let sy = y(s.price)
            plot.stroke(Path { $0.move(to: CGPoint(x: plotW * 0.40, y: sy)); $0.addLine(to: CGPoint(x: plotW, y: sy)) },
                        with: .color(.white.opacity(0.75)), style: StrokeStyle(lineWidth: s.daily ? 2 : 1, dash: [1, 4], dashPhase: 0))
            plot.draw(Text("Stops").font(.system(size: 10)).foregroundColor(.white.opacity(0.85)),
                      at: CGPoint(x: plotW * 0.40 - 4, y: sy), anchor: .trailing)
        }

        // Lines, then their tags pushed apart so they never cover each other
        var tags: [(y: CGFloat, line: Line)] = []
        let now = Line(price: last.c, label: "", color: .white, dash: [1, 3])
        let pick = picked.map { [Line(price: $0, label: "New alert", color: Ink.alert)] } ?? []
        for l in lines + [now] + pick where l.price >= lo && l.price <= hi {
            let ly = y(l.price)
            ctx.stroke(Path { $0.move(to: CGPoint(x: 0, y: ly)); $0.addLine(to: CGPoint(x: plotW, y: ly)) },
                       with: .color(l.color.opacity(l.label.isEmpty ? 0.6 : 1)), style: StrokeStyle(lineWidth: 1, dash: l.dash))
            tags.append((ly, l))
        }
        tags.sort { $0.y < $1.y }
        var prev: CGFloat = -20
        for i in tags.indices {
            tags[i].y = max(tags[i].y, prev + 16)
            prev = tags[i].y
        }
        var limit = plotH + 4
        for i in tags.indices.reversed() {
            tags[i].y = min(tags[i].y, limit)
            limit = tags[i].y - 16
        }
        for t in tags {
            let box = CGRect(x: plotW + 1, y: t.y - 7.5, width: axis - 1, height: 15)
            ctx.fill(Path(roundedRect: box, cornerRadius: 3), with: .color(t.line.color))
            ctx.draw(Text(Fmt.price(t.line.price)).font(.system(size: 10.5, weight: .semibold)).foregroundColor(Ink.bg),
                     at: CGPoint(x: box.midX, y: t.y))
            if !t.line.label.isEmpty {
                let label = ctx.resolve(Text(t.line.label).font(.system(size: 10.5, weight: .semibold)).foregroundColor(t.line.color))
                let s = label.measure(in: size)
                let back = CGRect(x: plotW - s.width - 7, y: t.y - 7.5, width: s.width + 6, height: 15)
                ctx.fill(Path(roundedRect: back, cornerRadius: 3), with: .color(Ink.bg.opacity(0.88)))
                ctx.draw(label, at: CGPoint(x: back.midX, y: t.y))
            }
        }
    }
}
