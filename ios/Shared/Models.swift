import Foundation

// Shapes of the server's JSON (snake_case keys are converted by the decoder).

struct MoversResponse: Decodable {
    var status: String
    var message: String?
    var updatedAt: Double?
    var gainers: [Mover]?
    var losers: [Mover]?
    var all: [Mover]?
}

struct Mover: Decodable, Identifiable, Hashable {
    var symbol: String
    var base: String
    var name: String?
    var lastPrice: Double
    var changePct: Double
    var quoteVolume: Double
    var rangePos: Double?
    var rank: Int?
    var id: String { symbol }
}

struct QuotesResponse: Decodable {
    struct Quote: Decodable {
        var base: String
        var lastPrice: Double
        var changePct: Double
    }
    var status: String
    var message: String?
    var bases: [String]?
    var names: [String: String]?
    var quotes: [String: Quote]?
}

/// One line of a Price Action setup, as shown in lists.
struct SideRead: Decodable {
    var side: String?
    var status: String
    var distancePct: Double?
    var R: Double?
    var reason: String?
}

struct SetupRead: Decodable {
    var status: String?
    var message: String?
    var dailyState: String?
    var bull: SideRead?
    var bear: SideRead?
    var lead: String?
    var zone: SideRead?
}

struct Plan: Decodable {
    struct Area: Decodable {
        var lo: Double
        var hi: Double
        var source: String?
    }
    var status: String
    var price: Double?
    var area: Area?
    var trigger: Double?
    var entry: Double?
    var stop: Double?
    var tp: Double?
    var tpSource: String?
    var stopPct: Double?
    var R: Double?
    var viable: Bool?
    var distancePct: Double?
    var flipLevel: Double?
    var note: String?
    var reason: String?
    var trend: String?
    var order: String?
}

struct Candle: Decodable {
    var t, o, h, l, c: Double
    init(from decoder: Decoder) throws {
        var a = try decoder.unkeyedContainer()
        t = try a.decode(Double.self)
        o = try a.decode(Double.self)
        h = try a.decode(Double.self)
        l = try a.decode(Double.self)
        c = try a.decode(Double.self)
    }
}

struct ChartData: Decodable {
    struct Zone: Decodable {
        var tf: String
        var kind: String
        var lo: Double
        var hi: Double
        var t: Double
        var touches: Int?
    }
    struct Pivot: Decodable {
        var t: Double
        var price: Double
        var label: String
        var tf: String
    }
    struct Scenarios: Decodable {
        var bull: Plan
        var bear: Plan
        var lead: String?
    }
    struct ZoneTrades: Decodable {
        var zlong: Plan
        var zshort: Plan
        var best: String?
    }
    struct Event: Decodable {
        var t: Double           // open of the breaking candle, ms
        var type: String        // BOS_UP, BOS_DN, CHOCH_UP, CHOCH_DN
        var level: Double
        var tf: String          // 4H, 1D
    }
    var events: [Event]?
    var candles: [Candle]
    var pivots: [Pivot]
    var zones: [Zone]
    var dailyState: String?
    var h4State: String?
    var scenarios: Scenarios
    var zoneTrades: ZoneTrades?
}

struct CoinResponse: Decodable {
    var status: String
    var message: String?
    var chart: ChartData?
    var manualLevels: [Double]?
}

struct PriceAlert: Codable, Identifiable, Hashable {
    var id: Int
    var coin: String
    var targetPrice: Double
    var alertPct: Double
    var status: String
    var note: String?
    var notifyOnTouch: Bool?
    var lastPrice: Double?
    var triggeredAt: String?
    var market: String?

    var isActive: Bool { status == "active" }
    /// Move still needed to reach the target, signed (+ = price has to rise).
    var movePct: Double? {
        guard let p = lastPrice, p > 0 else { return nil }
        return (targetPrice - p) / p * 100
    }
    var ticker: String { coin.hasSuffix("USDT") ? String(coin.dropLast(4)) : coin }
    var symbol: String { ticker + "USDT" }

    static func nearestFirst(_ a: PriceAlert, _ b: PriceAlert) -> Bool {
        abs(a.movePct ?? 999) < abs(b.movePct ?? 999)
    }
}

struct AlertsResponse: Decodable {
    var alerts: [PriceAlert]
    var defaultAlertPct: Double?
}

struct AlertWrite: Decodable {
    var ok: Bool
    var error: String?
    var warnings: [String]?
}

struct SignalRow: Decodable, Identifiable {
    var symbol: String
    var barTime: String
    var side: String
    var grade: String
    var entry: Double
    var stop: Double
    var tp: Double
    var stopPct: Double?
    var r: Double
    var setup: String?
    var id: String { symbol + barTime + side }
    var ticker: String { symbol.hasSuffix("USDT") ? String(symbol.dropLast(4)) : symbol }
}

/// Volume by price (20 days, an estimate from 1h candles) and likely stop areas.
struct Liquidity: Decodable {
    struct Profile: Decodable {
        var low: Double
        var step: Double
        var volumes: [Double]
        var poc: Double
        var valueLow: Double
        var valueHigh: Double
    }
    struct Stops: Decodable, Identifiable {
        var side: String        // above, below
        var price: Double
        var swings: Int
        var daily: Bool
        var distancePct: Double
        var id: String { "\(side)\(price)" }
    }
    var status: String
    var profile: Profile?
    var stops: [Stops]?
}
