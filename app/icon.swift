// Draws the app icon (1024 px PNG): the four-layer "Built on" pyramid on a dark tile.
import Cocoa
let size = 1024.0
let img = NSImage(size: NSSize(width: size, height: size))
img.lockFocus()
let tile = NSBezierPath(roundedRect: NSRect(x: 100, y: 100, width: 824, height: 824), xRadius: 185, yRadius: 185)
NSGradient(starting: NSColor(calibratedRed: 0.08, green: 0.10, blue: 0.18, alpha: 1),
           ending: NSColor(calibratedRed: 0.06, green: 0.08, blue: 0.13, alpha: 1))!.draw(in: tile, angle: -60)
let layers: [(NSColor, Double)] = [
    (NSColor(calibratedWhite: 0.88, alpha: 1), 0.28),
    (NSColor(calibratedRed: 0.145, green: 0.388, blue: 0.922, alpha: 1), 0.21),
    (NSColor(calibratedRed: 0.961, green: 0.620, blue: 0.043, alpha: 1), 0.14),
    (NSColor(calibratedWhite: 0.70, alpha: 1), 0.07),
]
let left = 230.0, width = 564.0, top = 760.0, h = 112.0, gap = 14.0
for (i, (color, inset)) in layers.enumerated() {
    let y1 = top - Double(i) * (h + gap), y0 = y1 - h
    let nextInset = inset - 0.07
    let p = NSBezierPath()
    p.move(to: NSPoint(x: left + width * inset, y: y1))
    p.line(to: NSPoint(x: left + width * (1 - inset), y: y1))
    p.line(to: NSPoint(x: left + width * (1 - nextInset), y: y0))
    p.line(to: NSPoint(x: left + width * nextInset, y: y0))
    p.close()
    color.setFill()
    p.fill()
}
img.unlockFocus()
let rep = NSBitmapImageRep(data: img.tiffRepresentation!)!
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
