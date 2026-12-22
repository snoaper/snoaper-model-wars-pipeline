// mw-check: runs a round's checks against a build, for its card on the Model Wars page.
//
//   mw-check <url> <script.js> [seconds]
//
// Opens the page in a WebKit view nobody sees (no cookies or storage are kept, sound is muted), waits for it to
// load and settle, then runs the script inside the page as the body of an async function, where it can use the
// page's own window.modelWars and controls. The script returns a JSON string. Prints one line of JSON:
// {"ok": true, "result": <what the script returned>} or {"ok": false, "why": "..."}. Built by mwp/checks.py.

import AppKit
import WebKit

func say(_ d: [String: Any], _ code: Int32) -> Never {
    if let j = try? JSONSerialization.data(withJSONObject: d), let s = String(data: j, encoding: .utf8) { print(s) }
    exit(code)
}

// WebKit stops a page whose window is covered: it draws no frames and its timers crawl, so a game stands still. This
// window is always under the others, and on a full-screen desktop it's covered completely, so it says it can be seen.
final class SeenWindow: NSWindow {
    override var occlusionState: NSWindow.OcclusionState { [.visible] }
}

final class Check: NSObject, WKNavigationDelegate {
    let url: URL, script: String, settle: Double
    var web: WKWebView!
    var window: NSWindow!
    var started = false

    init(url: URL, script: String, settle: Double) {
        self.url = url; self.script = script; self.settle = settle
    }

    func start() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.mediaTypesRequiringUserActionForPlayback = .all
        let size = NSSize(width: 1280, height: 720)
        web = WKWebView(frame: NSRect(origin: .zero, size: size), configuration: cfg)
        web.navigationDelegate = self
        // A real window, so the page draws and animates as it would for a visitor, but one nobody can see or click.
        let screen = NSScreen.main?.frame ?? NSRect(x: 0, y: 0, width: 1920, height: 1080)
        window = SeenWindow(contentRect: NSRect(x: screen.minX, y: screen.minY, width: size.width, height: size.height),
                            styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.alphaValue = 0.01
        window.ignoresMouseEvents = true
        window.level = NSWindow.Level(rawValue: NSWindow.Level.normal.rawValue - 1)
        window.collectionBehavior = [.transient, .ignoresCycle, .stationary]
        window.contentView = web
        window.orderFrontRegardless()
        web.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
        DispatchQueue.main.asyncAfter(deadline: .now() + 150) { say(["ok": false, "why": "the checks didn't finish in 150 s"], 1) }
    }

    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        if started { return }
        started = true
        DispatchQueue.main.asyncAfter(deadline: .now() + settle) { self.run() }
    }

    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) {
        say(["ok": false, "why": "the page failed to load: \(e.localizedDescription)"], 1)
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        say(["ok": false, "why": "the page failed to load: \(e.localizedDescription)"], 1)
    }

    func run() {
        web.callAsyncJavaScript(script, arguments: [:], in: nil, in: .page) { result in
            switch result {
            case .success(let v):
                guard let s = v as? String, let d = s.data(using: .utf8),
                      let obj = try? JSONSerialization.jsonObject(with: d) else {
                    say(["ok": false, "why": "the check script didn't return JSON"], 1)
                }
                say(["ok": true, "result": obj], 0)
            case .failure(let e):
                say(["ok": false, "why": "the check script failed: \(e.localizedDescription)"], 1)
            }
        }
    }
}

let args = CommandLine.arguments
guard args.count >= 3, let url = URL(string: args[1]), ["https", "http", "file"].contains(url.scheme ?? ""),
      let script = try? String(contentsOfFile: args[2], encoding: .utf8) else {
    say(["ok": false, "why": "usage: mw-check <url> <script.js> [seconds]"], 2)
}
let secs = args.count > 3 ? Double(args[3]) ?? 2 : 2
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let check = Check(url: url, script: script, settle: secs)
check.start()
app.run()
