import SwiftUI

/// The logo's world: near-black ink, white line work, and colour only where it means something.
enum Ink {
    static let bg = Color(red: 25 / 255, green: 25 / 255, blue: 25 / 255)
    static let panel = Color(red: 34 / 255, green: 34 / 255, blue: 34 / 255)
    static let line = Color(white: 0.24)
    static let dim = Color(white: 0.64)
    static let up = Color(red: 0.36, green: 0.84, blue: 0.56)
    static let down = Color(red: 1.0, green: 0.45, blue: 0.41)
    static let alert = Color(red: 1.0, green: 0.71, blue: 0.28)

    static func change(_ v: Double) -> Color { v > 0 ? up : v < 0 ? down : dim }
}

enum Fmt {
    static func price(_ v: Double) -> String {
        let a = abs(v)
        if a == 0 { return "0" }
        if a >= 10_000 { return number(v, 0, 0) }
        if a >= 100 { return number(v, 0, 2) }
        if a >= 1 { return number(v, 2, 4) }
        let digits = min(12, Int(-floor(log10(a))) + 3)
        return number(v, 0, digits)
    }
    static func pct(_ v: Double, _ d: Int = 2) -> String {
        (v > 0 ? "+" : v < 0 ? "−" : "") + number(abs(v), d, d) + "%"
    }
    static func plain(_ v: Double, _ d: Int = 1) -> String { number(v, d, d) }
    static func volume(_ v: Double) -> String {
        if v >= 1e9 { return "$" + number(v / 1e9, 1, 1) + "B" }
        if v >= 1e6 { return "$" + number(v / 1e6, 0, 0) + "M" }
        return "$" + number(v / 1e3, 0, 0) + "K"
    }
    static func parse(_ s: String) -> Double? {
        // accept "71,250.5" and "71250,5"
        var t = s.trimmingCharacters(in: .whitespaces).replacingOccurrences(of: " ", with: "")
        if t.contains(",") && t.contains(".") { t = t.replacingOccurrences(of: ",", with: "") }
        else if t.contains(",") {
            let parts = t.split(separator: ",", omittingEmptySubsequences: false)
            let thousands = parts.count > 2 || (parts.count == 2 && parts[1].count == 3 && parts[0] != "0")
            t = t.replacingOccurrences(of: ",", with: thousands ? "" : ".")
        }
        guard let v = Double(t), v.isFinite, v > 0 else { return nil }
        return v
    }
    static func date(_ iso: String) -> Date? {
        let f = ISO8601DateFormatter()
        if let d = f.date(from: iso) { return d }
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f.date(from: iso)
    }
    private static func number(_ v: Double, _ lo: Int, _ hi: Int) -> String {
        v.formatted(.number.precision(.fractionLength(lo...max(lo, hi))).locale(Locale(identifier: "en_US")))
    }
}

/// The zero-paradox mark: a band that runs through itself, a 0 in one loop and a pulse
/// in the other. Same geometry as the app icon, drawn with a transparent background.
struct ParadoxMark: View {
    var progress: Double = 1        // how much of the band is drawn
    var details = true              // the 0 and the pulse
    var runner: Double? = nil       // 0…1: a bright piece travelling round a dimmed band

    static let aspect: CGFloat = 0.8806 / 0.375

    static func point(_ t: Double, _ size: CGSize) -> CGPoint {
        let s = side(size), a = 0.3978 * s
        let d = 1 + sin(t) * sin(t)
        return CGPoint(x: size.width / 2 + a * cos(t) / d, y: size.height / 2 + a * sin(t) * cos(t) / d)
    }
    private static func side(_ size: CGSize) -> CGFloat { min(size.width / 0.8806, size.height / 0.375) }

    private static func path(_ t0: Double, _ t1: Double, _ size: CGSize) -> Path {
        var p = Path()
        let n = 240
        for i in 0...n {
            let q = point(t0 + (t1 - t0) * Double(i) / Double(n), size)
            if i == 0 { p.move(to: q) } else { p.addLine(to: q) }
        }
        return p
    }

    var body: some View {
        Canvas { ctx, size in
            let s = Self.side(size)
            let outer = 0.085 * s, inner = 0.040 * s
            func band(_ g: inout GraphicsContext, _ t0: Double, _ t1: Double, _ alpha: Double) {
                g.blendMode = .normal
                g.stroke(Self.path(t0, t1, size), with: .color(.white.opacity(alpha)),
                         style: StrokeStyle(lineWidth: outer, lineJoin: .round))
                g.blendMode = .destinationOut
                g.stroke(Self.path(t0 - 0.03, t1 + 0.03, size), with: .color(.black),
                         style: StrokeStyle(lineWidth: inner, lineJoin: .round))
            }
            let alpha = runner == nil ? 1.0 : 0.22
            ctx.drawLayer { g in
                // Drawing starts at the right-hand end; the crossing is at π/2 (over) and 3π/2 (under).
                let end = 2 * Double.pi * min(1, max(0, progress))
                band(&g, 0, end, alpha)
                let c0 = Double.pi / 2 - 0.42, c1 = Double.pi / 2 + 0.42
                if progress >= 1 {
                    g.blendMode = .destinationOut
                    g.stroke(Self.path(c0 + 0.04, c1 - 0.04, size), with: .color(.black),
                             style: StrokeStyle(lineWidth: outer + 0.03 * s))
                    band(&g, c0, c1, alpha)
                }
            }
            if let runner {
                ctx.drawLayer { g in
                    let t = 2 * Double.pi * runner
                    band(&g, t, t + 0.9, 1)
                }
            }
            guard details else { return }
            let mid = size.height / 2, a = 0.3978 * s
            let zero = CGRect(x: size.width / 2 - a * 0.55 - 0.0425 * s, y: mid - 0.065 * s, width: 0.085 * s, height: 0.13 * s)
            let hole = zero.insetBy(dx: zero.width * 0.30, dy: zero.height * 0.225)
            var z = Path(roundedRect: zero, cornerRadius: zero.width / 2)
            z.addPath(Path(roundedRect: hole, cornerRadius: hole.width / 2))
            ctx.fill(z, with: .color(.white), style: FillStyle(eoFill: true))
            var pulse = Path()
            let u = 0.05 * s, rx = size.width / 2 + a * 0.55
            let beat: [(CGFloat, CGFloat)] = [(-1.6, 0), (-0.5, 0), (-0.15, -1.3), (0.25, 0.7), (0.55, 0), (1.6, 0)]
            for (i, b) in beat.enumerated() {
                let q = CGPoint(x: rx + b.0 * u, y: mid + b.1 * u)
                if i == 0 { pulse.move(to: q) } else { pulse.addLine(to: q) }
            }
            ctx.stroke(pulse, with: .color(.white), style: StrokeStyle(lineWidth: 0.016 * s, lineCap: .round, lineJoin: .round))
        }
        .aspectRatio(Self.aspect, contentMode: .fit)
        .accessibilityHidden(true)
    }
}
