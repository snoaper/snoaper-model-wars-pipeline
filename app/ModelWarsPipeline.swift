// Snoaper Model Wars Pipeline.app: the dashboard in its own window.
// Starts `mw dashboard` (on 127.0.0.1 only) unless one is already running, shows it, and stops it again on quit.
import Cocoa
import WebKit

let port = 8787
let home = URL(string: "http://127.0.0.1:\(port)/")!
// The Arena's focus button also sets the window to this size (the size the window had when this was asked for,
// 19 December 2026), keeping its top-left corner; leaving focus puts the window back as it was.
let focusSize = NSSize(width: 1434, height: 1086)

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    var web: WKWebView!
    var server: Process?
    var waited = 0.0

    var project: String {
        (Bundle.main.object(forInfoDictionaryKey: "MWPProjectPath") as? String) ?? ""
    }
    var logPath: String { project + "/data/logs/dashboard-app.log" }

    func applicationDidFinishLaunching(_ note: Notification) {
        buildMenu()
        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "mwp")  // the page says when focus mode turns on or off
        config.mediaTypesRequiringUserActionForPlayback = []  // the upload fanfare plays without a click first
        web = WKWebView(frame: .zero, configuration: config)
        web.navigationDelegate = self
        web.uiDelegate = self
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1680, height: 1050),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.title = "Snoaper Model Wars Pipeline"
        window.collectionBehavior = [.fullScreenPrimary]
        window.backgroundColor = NSColor(calibratedRed: 0.90, green: 0.906, blue: 0.922, alpha: 1)
        window.contentView = web
        window.center()
        window.setFrameAutosaveName("ModelWarsDashboard")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        show(message: "Starting the dashboard…")
        isUp { up in
            if up { self.web.load(URLRequest(url: home)) } else { self.startServer() }
        }
    }

    // ---------- focus mode: the Arena alone, at the focus size ----------

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "mwp", let body = message.body as? [String: Any] else { return }
        if let on = body["focus"] as? Bool { setFocusSize(on) }
        if let text = body["copy"] as? String {   // the History's Prompt button
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(text, forType: .string)
        }
    }

    func setFocusSize(_ on: Bool) {
        guard let window = window, !window.styleMask.contains(.fullScreen) else { return }
        let key = "MWPFrameBeforeFocus"
        let defaults = UserDefaults.standard
        if on {
            if defaults.string(forKey: key) == nil { defaults.set(NSStringFromRect(window.frame), forKey: key) }
            let f = window.frame
            var target = NSRect(x: f.minX, y: f.maxY - focusSize.height, width: focusSize.width, height: focusSize.height)
            if let screen = window.screen ?? NSScreen.main {
                let v = screen.visibleFrame
                target.origin.x = max(v.minX, min(target.origin.x, v.maxX - target.width))
                target.origin.y = max(v.minY, min(target.origin.y, v.maxY - target.height))
            }
            window.setFrame(target, display: true, animate: true)
        } else if let saved = defaults.string(forKey: key) {
            defaults.removeObject(forKey: key)
            window.setFrame(NSRectFromString(saved), display: true, animate: true)
        }
    }

    // ---------- the dashboard server ----------

    func isUp(_ done: @escaping (Bool) -> Void) {
        var req = URLRequest(url: home.appendingPathComponent("api/state"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 2)
        req.httpMethod = "GET"
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200
            DispatchQueue.main.async { done(ok) }
        }.resume()
    }

    func startServer() {
        guard !project.isEmpty, FileManager.default.fileExists(atPath: project + "/mw") else {
            show(message: "Can't find the pipeline folder.", detail: "This app was built for \(project). Rebuild it with app/build.sh from the pipeline's folder.")
            return
        }
        try? FileManager.default.createDirectory(atPath: project + "/data/logs", withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: logPath, contents: nil)
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        p.arguments = ["-I", project + "/mw", "dashboard", "--port", String(port), "--exit-with-parent"]
        p.currentDirectoryURL = URL(fileURLWithPath: project)
        if let log = FileHandle(forWritingAtPath: logPath) {
            p.standardOutput = log
            p.standardError = log
        }
        p.terminationHandler = { proc in
            DispatchQueue.main.async {
                if self.server === proc && !self.quitting {
                    self.show(message: "The dashboard stopped.", detail: self.logTail())
                }
            }
        }
        do {
            try p.run()
            server = p
        } catch {
            show(message: "Couldn't start the dashboard.", detail: error.localizedDescription)
            return
        }
        waitForServer()
    }

    func waitForServer() {
        isUp { up in
            if up {
                self.web.load(URLRequest(url: home))
            } else if self.waited < 60, self.server?.isRunning == true {
                self.waited += 0.5
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.waitForServer() }
            } else if self.server?.isRunning == true {
                self.show(message: "The dashboard is taking a long time to start.", detail: self.logTail())
            }
        }
    }

    func logTail() -> String {
        guard let s = try? String(contentsOfFile: logPath, encoding: .utf8) else { return "" }
        return s.split(separator: "\n").suffix(12).joined(separator: "\n")
    }

    var quitting = false
    func applicationWillTerminate(_ note: Notification) {
        quitting = true
        if let p = server, p.isRunning {
            p.terminate()
            let deadline = Date().addingTimeInterval(3)
            while p.isRunning && Date() < deadline { usleep(50_000) }
            if p.isRunning { kill(p.processIdentifier, SIGKILL) }
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { true }

    // ---------- the page ----------

    func show(message: String, detail: String = "") {
        let esc = { (s: String) in s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;") }
        web.loadHTMLString("""
        <!DOCTYPE html><html><head><meta charset="utf-8"><style>
        body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#e6e7eb;color:#111827;font:16px -apple-system,system-ui,sans-serif}
        @media (prefers-color-scheme:dark){body{background:#0b0f17;color:#e5e7eb}}
        div{max-width:760px;padding:32px}h1{font-size:26px;margin:0 0 12px}pre{white-space:pre-wrap;font-size:12.5px;opacity:.8}
        </style></head><body><div><h1>\(esc(message))</h1><pre>\(esc(detail))</pre></div></body></html>
        """, baseURL: nil)
    }

    // Links to other sites (snoaper.uk, play pages) open in the default browser.
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let url = action.request.url, let host = url.host, host != "127.0.0.1", url.scheme == "http" || url.scheme == "https" {
            NSWorkspace.shared.open(url)
            decisionHandler(.cancel)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { NSWorkspace.shared.open(url) }
        return nil
    }

    // ---------- menus ----------

    @objc func reload(_ sender: Any?) { web.load(URLRequest(url: home)) }
    @objc func zoomIn(_ sender: Any?) { web.pageZoom = min(web.pageZoom + 0.1, 3) }
    @objc func zoomOut(_ sender: Any?) { web.pageZoom = max(web.pageZoom - 0.1, 0.5) }
    @objc func zoomReset(_ sender: Any?) { web.pageZoom = 1 }

    func buildMenu() {
        let main = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) {
            let holder = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            let m = NSMenu(title: title)
            items.forEach { m.addItem($0) }
            holder.submenu = m
            main.addItem(holder)
        }
        func item(_ title: String, _ action: Selector?, _ key: String, _ mods: NSEvent.ModifierFlags = [.command], target: AnyObject? = nil) -> NSMenuItem {
            let i = NSMenuItem(title: title, action: action, keyEquivalent: key)
            i.keyEquivalentModifierMask = mods
            i.target = target
            return i
        }
        menu("Snoaper Model Wars Pipeline", [
            item("About Snoaper Model Wars Pipeline", #selector(NSApplication.orderFrontStandardAboutPanel(_:)), ""),
            .separator(),
            item("Hide Snoaper Model Wars Pipeline", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            item("Show All", #selector(NSApplication.unhideAllApplications(_:)), ""),
            .separator(),
            item("Quit Snoaper Model Wars Pipeline", #selector(NSApplication.terminate(_:)), "q"),
        ])
        menu("Edit", [
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        menu("View", [
            item("Reload", #selector(reload(_:)), "r", target: self),
            .separator(),
            item("Actual Size", #selector(zoomReset(_:)), "0", target: self),
            item("Zoom In", #selector(zoomIn(_:)), "+", target: self),
            item("Zoom Out", #selector(zoomOut(_:)), "-", target: self),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        menu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Zoom", #selector(NSWindow.performZoom(_:)), ""),
        ])
        NSApp.mainMenu = main
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
