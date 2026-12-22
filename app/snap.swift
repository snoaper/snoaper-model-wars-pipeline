// mw-snap: takes a screenshot of a build for its card on the Model Wars page.
//
//   mw-snap <url> <out.jpg> [width height seconds]
//
// Opens the page in a WebKit view nobody sees (no cookies or storage are kept, sound is muted), waits, and saves
// what it shows as a JPEG. A game often shows nothing until a key is pressed, so if the picture is nearly all one
// colour it presses Space and Enter and clicks the middle once, waits again and takes another. It prints one line
// of JSON: {"ok": true, "flat": false, "pressed": false} or {"ok": false, "why": "..."}. Built by mwp/screenshot.py.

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

final class Snap: NSObject, WKNavigationDelegate {
    let url: URL, out: URL, size: NSSize, wait: Double
    var web: WKWebView!
    var window: NSWindow!
    var pressed = false
    var shot = false

    init(url: URL, out: URL, size: NSSize, wait: Double) {
        self.url = url; self.out = out; self.size = size; self.wait = wait
    }

    func start() {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.mediaTypesRequiringUserActionForPlayback = .all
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
        DispatchQueue.main.asyncAfter(deadline: .now() + 60) { say(["ok": false, "why": "the page didn't finish in 60 s"], 1) }
    }

    func webView(_ w: WKWebView, didFinish n: WKNavigation!) {
        if shot { return }
        shot = true
        DispatchQueue.main.asyncAfter(deadline: .now() + wait) { self.take() }
    }

    func webView(_ w: WKWebView, didFail n: WKNavigation!, withError e: Error) {
        say(["ok": false, "why": "the page failed to load: \(e.localizedDescription)"], 1)
    }

    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!, withError e: Error) {
        say(["ok": false, "why": "the page failed to load: \(e.localizedDescription)"], 1)
    }

    func take() {
        let c = WKSnapshotConfiguration()
        c.rect = NSRect(origin: .zero, size: size)
        c.snapshotWidth = NSNumber(value: Double(size.width))
        web.takeSnapshot(with: c) { img, err in
            guard let img = img, let tiff = img.tiffRepresentation, let rep = NSBitmapImageRep(data: tiff) else {
                say(["ok": false, "why": "no picture: \(err?.localizedDescription ?? "unknown")"], 1)
            }
            let flat = Snap.isFlat(rep)
            if flat && !self.pressed {
                self.pressed = true
                let js = """
                (function(){
                  var t = document.activeElement || document.body;
                  ['keydown','keyup'].forEach(function(k){
                    [' ','Enter'].forEach(function(key){
                      var code = key === ' ' ? 'Space' : 'Enter', kc = key === ' ' ? 32 : 13;
                      var e = new KeyboardEvent(k, {key: key, code: code, keyCode: kc, which: kc, bubbles: true});
                      t.dispatchEvent(e); window.dispatchEvent(e); document.dispatchEvent(e);
                    });
                  });
                  var x = innerWidth / 2, y = innerHeight / 2, el = document.elementFromPoint(x, y) || document.body;
                  ['pointerdown','mousedown','pointerup','mouseup','click'].forEach(function(k){
                    var E = k.indexOf('pointer') === 0 ? PointerEvent : MouseEvent;
                    el.dispatchEvent(new E(k, {clientX: x, clientY: y, bubbles: true, cancelable: true}));
                  });
                })();
                """
                self.web.evaluateJavaScript(js) { _, _ in
                    DispatchQueue.main.asyncAfter(deadline: .now() + self.wait) { self.take() }
                }
                return
            }
            guard let jpg = rep.representation(using: .jpeg, properties: [.compressionFactor: 0.82]) else {
                say(["ok": false, "why": "couldn't make a JPEG"], 1)
            }
            do { try jpg.write(to: self.out) } catch { say(["ok": false, "why": "couldn't save it: \(error.localizedDescription)"], 1) }
            say(["ok": true, "flat": flat, "pressed": self.pressed, "bytes": jpg.count,
                 "width": rep.pixelsWide, "height": rep.pixelsHigh], 0)
        }
    }

    // Nearly all one colour: 97% of a grid of samples within a small distance of the first one's colour.
    static func isFlat(_ rep: NSBitmapImageRep) -> Bool {
        let w = rep.pixelsWide, h = rep.pixelsHigh
        guard w > 0, h > 0, let first = rep.colorAt(x: w / 2, y: h / 2)?.usingColorSpace(.sRGB) else { return true }
        var same = 0, all = 0
        for i in 0..<40 {
            for j in 0..<24 {
                guard let c = rep.colorAt(x: (i * w) / 40 + w / 80, y: (j * h) / 24 + h / 48)?.usingColorSpace(.sRGB) else { continue }
                all += 1
                let d = abs(c.redComponent - first.redComponent) + abs(c.greenComponent - first.greenComponent)
                    + abs(c.blueComponent - first.blueComponent)
                if d < 0.06 { same += 1 }
            }
        }
        return all == 0 || Double(same) / Double(all) > 0.97
    }
}

let args = CommandLine.arguments
guard args.count >= 3, let url = URL(string: args[1]), ["https", "http", "file"].contains(url.scheme ?? "") else {
    say(["ok": false, "why": "usage: mw-snap <url> <out.jpg> [width height seconds]"], 2)
}
let w = args.count > 3 ? Double(args[3]) ?? 960 : 960
let h = args.count > 4 ? Double(args[4]) ?? 540 : 540
let secs = args.count > 5 ? Double(args[5]) ?? 4 : 4
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let snap = Snap(url: url, out: URL(fileURLWithPath: args[2]), size: NSSize(width: w, height: h), wait: secs)
snap.start()
app.run()
