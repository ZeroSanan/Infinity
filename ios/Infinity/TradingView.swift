import SwiftUI
import WebKit

/// TradingView's free Advanced Chart widget, the same one the dashboard opens: all its
/// timeframes, indicators and drawing tools, on Binance prices. TradingView is told only
/// the symbol and the dashboard's address; the login never enters this web view.
struct TradingViewScreen: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @AppStorage("tradingview.timeframe") private var frame = "240"
    var coin: CoinRef

    @State private var failed = false
    @State private var attempt = 0

    private let frames = [("15", "15m"), ("60", "1h"), ("240", "4H"), ("D", "1D"), ("W", "1W")]

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                Picker("Timeframe", selection: $frame) {
                    ForEach(frames, id: \.0) { Text($0.1).tag($0.0) }
                }
                .pickerStyle(.segmented).padding(.horizontal, 12).padding(.vertical, 8)
                if failed {
                    StateView(title: "The TradingView chart didn't load", detail: "Check your connection and try again.") {
                        failed = false
                        attempt += 1
                    }
                    .frame(maxHeight: .infinity)
                } else {
                    TradingViewWeb(html: html, base: Vault.login?.server) { failed = true }
                        .id(attempt).ignoresSafeArea(.container, edges: .bottom)
                }
            }
            .background(Ink.bg.ignoresSafeArea())
            .navigationTitle("\(coin.ticker) \(coin.market == "futures" ? "futures" : "spot")").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Done") { dismiss() } }
                ToolbarItem(placement: .primaryAction) {
                    Button("Open in TradingView", systemImage: "arrow.up.right.square") {
                        var c = URLComponents(string: "https://www.tradingview.com/chart/")
                        c?.queryItems = [URLQueryItem(name: "symbol", value: symbol)]
                        if let u = c?.url { openURL(u) }
                    }
                }
            }
        }
        .preferredColorScheme(.dark)
    }

    private var symbol: String { coin.tradingView + (coin.market == "futures" ? ".P" : "") }

    private var html: String {
        TradingViewWeb.page(script: "advanced-chart", options: [
            "autosize": true, "symbol": symbol, "interval": frame, "timezone": "Etc/UTC", "theme": "dark", "style": "1",
            "locale": "en", "allow_symbol_change": true, "hide_side_toolbar": false, "withdateranges": true,
            "save_image": false, "calendar": false, "backgroundColor": "#191919", "support_host": "https://www.tradingview.com",
        ])
    }
}

extension CoinRef {
    /// Spot symbol on TradingView, e.g. BINANCE:BTCUSDT.
    var tradingView: String { "BINANCE:\(ticker.uppercased().filter { $0.isASCII && ($0.isLetter || $0.isNumber) })USDT" }
}

/// One TradingView widget filling the view.
struct TradingViewWeb: UIViewRepresentable {
    var html: String
    var base: URL?
    /// Where tapped links go; Safari or the TradingView app when not set.
    var link: ((URL) -> Void)?
    var failed: () -> Void

    static func page(script: String, options: [String: Any]) -> String {
        let data = (try? JSONSerialization.data(withJSONObject: options, options: [.sortedKeys])) ?? Data("{}".utf8)
        return """
        <!DOCTYPE html><html><head><meta charset="utf-8">
        <meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover">
        <style>html,body{margin:0;height:100%;background:#191919;overflow:hidden}
        .tradingview-widget-container,.tradingview-widget-container__widget{height:100%;width:100%}</style></head>
        <body><div class="tradingview-widget-container"><div class="tradingview-widget-container__widget"></div>
        <script src="https://s3.tradingview.com/external-embedding/embed-widget-\(script).js" async
         onerror="window.webkit.messageHandlers.failed.postMessage('')">\(String(decoding: data, as: UTF8.self))</script>
        </div></body></html>
        """
    }

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.userContentController.add(context.coordinator, name: "failed")
        let v = WKWebView(frame: .zero, configuration: config)
        v.isOpaque = false
        v.backgroundColor = UIColor(Ink.bg)
        v.scrollView.backgroundColor = UIColor(Ink.bg)
        v.scrollView.isScrollEnabled = false        // the chart handles its own touches
        v.navigationDelegate = context.coordinator
        v.uiDelegate = context.coordinator
        return v
    }

    func updateUIView(_ v: WKWebView, context: Context) {
        context.coordinator.failed = failed
        context.coordinator.link = link
        guard context.coordinator.shown != html else { return }
        context.coordinator.shown = html
        context.coordinator.base = base
        v.loadHTMLString(html, baseURL: base)
    }

    static func dismantleUIView(_ v: WKWebView, coordinator: Coordinator) {
        v.configuration.userContentController.removeScriptMessageHandler(forName: "failed")
        v.stopLoading()
    }

    final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        var shown = ""
        var base: URL?
        var failed: () -> Void = {}
        var link: ((URL) -> Void)?

        func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) { failed() }

        /// The page itself stays put: tapped links open in Safari or the TradingView app.
        func webView(_ v: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            let main = action.targetFrame?.isMainFrame ?? true
            guard main, action.navigationType == .linkActivated else { return decisionHandler(.allow) }
            open(action.request.url)
            decisionHandler(.cancel)
        }

        func webView(_ v: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                     for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
            open(action.request.url)
            return nil
        }

        func webViewWebContentProcessDidTerminate(_ v: WKWebView) { v.loadHTMLString(shown, baseURL: base) }

        private func open(_ url: URL?) {
            guard let url, url.scheme == "https" else { return }
            if let link { link(url) } else { UIApplication.shared.open(url) }
        }
    }
}
