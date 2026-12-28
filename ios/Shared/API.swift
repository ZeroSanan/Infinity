import Foundation

enum APIError: LocalizedError {
    case signedOut
    case message(String)

    var errorDescription: String? {
        switch self {
        case .signedOut: return "Your session ended. Sign in again."
        case .message(let m): return m
        }
    }
}

/// Redirects are never followed: the login cookie arrives on a redirect response, and
/// no request may be sent on to another address.
private final class NoRedirect: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

enum API {
    static let cookieName = "infinity_session"

    private static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.httpShouldSetCookies = false      // the cookie is kept in Vault and sent by hand
        c.httpCookieStorage = nil
        c.timeoutIntervalForRequest = 45    // a first Price Action read of many coins is slow
        return URLSession(configuration: c)
    }()

    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()

    // MARK: Sign in

    /// "trade.example.com" → https URL. Plain http is refused: it would expose the login.
    static func serverURL(_ text: String) -> URL? {
        var s = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        if s.hasPrefix("http://") { return nil }
        if !s.hasPrefix("https://") { s = "https://" + s }
        guard let c = URLComponents(string: s), let host = c.host, host.contains("."), c.user == nil else { return nil }
        var out = URLComponents()
        out.scheme = "https"
        out.host = host
        out.port = c.port
        return out.url
    }

    static func signIn(server: URL, user: String, password: String) async throws -> Vault.Login {
        var req = URLRequest(url: server.appendingPathComponent("login"))
        req.httpMethod = "POST"
        req.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        req.httpBody = Data("username=\(form(user))&password=\(form(password))&remember=on".utf8)
        let (data, http) = try await send(req)
        if http.statusCode == 401 {
            let locked = String(decoding: data, as: UTF8.self).contains("Too many attempts")
            throw APIError.message(locked ? "Too many attempts. Wait 15 minutes, then try again."
                                          : "Wrong username or password.")
        }
        guard http.statusCode == 302, let cookie = sessionCookie(http) else {
            throw APIError.message("This address didn't answer like an Infinity server.")
        }
        return Vault.Login(server: server, cookie: cookie, user: user, savedAt: Date())
    }

    private static func form(_ s: String) -> String {
        let ok = CharacterSet(charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
        return s.addingPercentEncoding(withAllowedCharacters: ok) ?? ""
    }

    private static func sessionCookie(_ http: HTTPURLResponse) -> String? {
        guard let url = http.url, let raw = http.value(forHTTPHeaderField: "Set-Cookie") else { return nil }
        let cookies = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": raw], for: url)
        return cookies.first { $0.name == cookieName && !$0.value.isEmpty }?.value
    }

    private static func send(_ req: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (data, resp) = try await session.data(for: req, delegate: NoRedirect())
            guard let http = resp as? HTTPURLResponse else { throw APIError.message("No answer from the server.") }
            return (data, http)
        } catch let e as URLError where e.code != .cancelled {
            throw APIError.message(e.code == .notConnectedToInternet
                                   ? "You're offline." : "Can't reach the server. Check your connection and try again.")
        }
    }

    // MARK: Requests

    static func raw(_ path: String, _ query: [String: String] = [:], method: String = "GET",
                    body: [String: Any]? = nil) async throws -> Data {
        #if DEBUG
        if Demo.on { return try Demo.data(path, query) }
        #endif
        guard let login = Vault.login,
              var parts = URLComponents(url: login.server, resolvingAgainstBaseURL: false) else { throw APIError.signedOut }
        parts.path = path
        if !query.isEmpty { parts.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
        guard let url = parts.url else { throw APIError.message("Bad address.") }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("\(cookieName)=\(login.cookie)", forHTTPHeaderField: "Cookie")
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, http) = try await send(req)
        if http.statusCode == 401 { throw APIError.signedOut }
        // The server renews the cookie on every answer; keep a fresh one once a day so an
        // app in use never reaches the 90-day limit.
        if Date().timeIntervalSince(login.savedAt) > 86_400, let fresh = sessionCookie(http), Vault.login == login {
            var l = login
            l.cookie = fresh
            l.savedAt = Date()
            Vault.login = l
        }
        // 4xx answers with a JSON {"error": …} are read by the caller; a 5xx may explain itself too
        if http.statusCode >= 500, let e = try? decoder.decode(ServerError.self, from: data) { throw APIError.message(e.error) }
        if http.statusCode >= 500 || (300..<400).contains(http.statusCode) {
            throw APIError.message("The server had a problem (HTTP \(http.statusCode)).")
        }
        return data
    }

    static func get<T: Decodable>(_ path: String, _ query: [String: String] = [:], as type: T.Type = T.self) async throws -> T {
        try decode(try await raw(path, query))
    }

    static func decode<T: Decodable>(_ data: Data) throws -> T {
        do { return try decoder.decode(T.self, from: data) } catch {
            #if DEBUG
            print("decode \(T.self): \(error)")
            #endif
            throw APIError.message("The server sent something this version of the app can't read.")
        }
    }

    private struct ServerError: Decodable { var error: String }

    // MARK: Endpoints

    static func movers(market: String, universe: String) async throws -> MoversResponse {
        var q = ["market": market, "universe": universe]
        if universe == "stocks" { q["min_vol"] = "0" }      // every stock, however quiet (nights, weekends)
        let r: MoversResponse = try await get("/api/movers", q)
        if r.status != "ok" { throw APIError.message(r.message ?? "Movers are unavailable right now.") }
        return r
    }

    static func setups(_ symbols: [String], market: String) async throws -> [String: SetupRead] {
        try await get("/api/movers/pam", ["market": market, "symbols": symbols.prefix(50).joined(separator: ",")])
    }

    static func coin(_ symbol: String, market: String) async throws -> CoinResponse {
        try await get("/api/movers/pam/\(symbol)", ["market": market])
    }

    static func liquidity(_ symbol: String, market: String) async throws -> Liquidity {
        try await get("/api/pam/\(symbol)/liquidity", ["market": market])
    }

    static func quotes(_ symbols: [String], market: String) async throws -> [String: QuotesResponse.Quote] {
        let r: QuotesResponse = try await get("/api/movers/quotes", ["market": market, "symbols": symbols.joined(separator: ",")])
        if r.status != "ok" { throw APIError.message(r.message ?? "Prices are unavailable right now.") }
        return r.quotes ?? [:]
    }

    /// Every coin that can be opened, and the company names of the stocks among them.
    static func bases(market: String) async throws -> (all: [String], names: [String: String]) {
        let r: QuotesResponse = try await get("/api/movers/quotes", ["market": market])
        return (r.bases ?? [], r.names ?? [:])
    }

    static func alerts() async throws -> [PriceAlert] {
        let r: AlertsResponse = try await get("/api/price-alerts")
        return r.alerts
    }

    static func signals() async throws -> [SignalRow] { try await get("/api/pam/signals") }

    static func saveAlert(id: Int?, coin: String, market: String, target: Double, band: Double,
                          note: String, onTouch: Bool) async throws -> [String] {
        var body: [String: Any] = ["target_price": target, "alert_pct": band, "note": note, "notify_on_touch": onTouch]
        if id == nil {
            body["coin"] = coin
            body["market"] = market
        }
        let data = try await raw(id.map { "/api/price-alerts/\($0)" } ?? "/api/price-alerts",
                                 method: id == nil ? "POST" : "PUT", body: body)
        let r: AlertWrite = try decode(data)
        if !r.ok { throw APIError.message(r.error ?? "The alert wasn't saved.") }
        return r.warnings ?? []
    }

    static func deleteAlert(_ id: Int) async throws {
        let r: AlertWrite = try decode(try await raw("/api/price-alerts/\(id)", method: "DELETE"))
        if !r.ok { throw APIError.message(r.error ?? "The alert wasn't deleted.") }
    }
}

#if DEBUG
/// Debug builds started with `-demo` read bundled sample data instead of a server.
enum Demo {
    static let on = ProcessInfo.processInfo.arguments.contains("-demo")
    static var screen: String {
        let a = ProcessInfo.processInfo.arguments
        guard let i = a.firstIndex(of: "-screen"), i + 1 < a.count else { return "movers" }
        return a[i + 1]
    }
    static func data(_ path: String, _ query: [String: String]) throws -> Data {
        let name: String
        switch path {
        case "/api/movers": name = "movers"
        case "/api/movers/pam": name = "pam"
        case "/api/movers/quotes": name = query["symbols"] == nil ? "bases" : "quotes"
        case "/api/price-alerts": name = "alerts"
        case "/api/pam/signals": name = "signals"
        case "/api/events": name = "events"
        case "/api/paper/trades": name = "paper-trades"
        case "/api/paper/stats": name = "paper-stats"
        case "/api/paper/preview": name = "paper-preview"
        default: name = path.hasPrefix("/api/movers/pam/") ? "coin" : "none"
        }
        guard let url = Bundle.main.url(forResource: "demo-\(name)", withExtension: "json") else {
            throw APIError.message("No demo data for \(path)")
        }
        return try Data(contentsOf: url)
    }
}
#endif
