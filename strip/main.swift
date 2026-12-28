// quack-strip: a small bar at the top of the screen that shows what Quack heard, before it goes to Claude Code.
//
//   stdin    one JSON object per line: {"state": "...", "text": "...", "id": 3, "hold": 1.5}
//              listening | transcribing | pending | held | typed | sent | cancelled | hide
//              pending: text that is sent after "hold" seconds (0: the countdown waits, you are talking)
//              hotkey: reserves the push-to-talk key in "text", e.g. "control+option+space"
//   stdout   "ready" once, then "cancel <id>" when a pending text is clicked;
//            "hotkey ok", "hotkey taken" or "hotkey unknown", then "down" and "up" when that key goes down and up
//
// The key is a Carbon hot key: macOS tells this helper about that one combination only, so it needs no
// permission and sees nothing else you type.
//
// It never becomes the active app and never takes the keyboard. Only a pending text can be clicked; in every
// other state clicks go through to what is below. It quits when stdin closes, so it ends with the listener.
// Build: swiftc -O -o build/quack-strip strip/main.swift (bin/quack does it when needed).

import AppKit
import Carbon.HIToolbox

struct Message: Decodable {
    var state: String
    var text: String?
    var id: Int?
    var hold: Double?
}

final class Panel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }
}

final class StripView: NSVisualEffectView {
    var onClick: () -> Void = {}
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func hitTest(_ point: NSPoint) -> NSView? { super.hitTest(point) == nil ? nil : self }
    override func mouseDown(with event: NSEvent) { onClick() }
}

final class Strip {
    let width: CGFloat = 620, pad: CGFloat = 14
    let panel: Panel
    let view = StripView()
    let label = NSTextField(labelWithString: "")
    let body = NSTextField(wrappingLabelWithString: "")
    let bar = CALayer()
    var hideTimer: Timer?
    var pendingId: Int?

    init() {
        panel = Panel(contentRect: NSRect(x: 0, y: 0, width: width, height: 40),
                      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.level = .statusBar
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.ignoresMouseEvents = true

        view.material = .hudWindow
        view.blendingMode = .behindWindow
        view.state = .active
        view.appearance = NSAppearance(named: .darkAqua)
        view.wantsLayer = true
        view.layer?.cornerRadius = 14
        view.layer?.masksToBounds = true
        label.font = .systemFont(ofSize: 11, weight: .semibold)
        body.font = .systemFont(ofSize: 15)
        body.textColor = .labelColor
        body.maximumNumberOfLines = 4
        body.cell?.truncatesLastVisibleLine = true
        body.isSelectable = false
        bar.backgroundColor = NSColor.systemYellow.cgColor
        bar.anchorPoint = .zero
        view.addSubview(label)
        view.addSubview(body)
        view.layer?.addSublayer(bar)
        panel.contentView = view
        view.onClick = { [weak self] in
            guard let self, let id = self.pendingId else { return }
            self.pendingId = nil
            print("cancel \(id)")
            fflush(stdout)
        }
    }

    func show(_ m: Message) {
        hideTimer?.invalidate()
        bar.removeAllAnimations()
        pendingId = nil
        let hold = m.hold ?? 0
        var title = "", color = NSColor.secondaryLabelColor, seconds = 0.0
        switch m.state {
        case "listening": (title, color) = ("Listening", .systemGreen)
        case "transcribing": (title, color) = ("Transcribing", .systemYellow)
        case "pending":
            (title, color) = (hold > 0 ? "Sending. Click or say \"cancel\" to stop" : "Listening for more", .systemYellow)
            pendingId = m.id
        case "held": (title, color, seconds) = ("Held until Claude is ready", .systemOrange, 4)
        case "typed": (title, color, seconds) = ("In the input box, not sent: press Enter or say \"send\"", .systemOrange, 5)
        case "sent": (title, color, seconds) = ("Sent", .systemGreen, 1.2)
        case "cancelled": (title, color, seconds) = ("Cancelled, not sent", .systemRed, 1.5)
        default:
            panel.orderOut(nil)
            return
        }
        label.stringValue = title
        label.textColor = color
        body.stringValue = m.text ?? ""
        panel.ignoresMouseEvents = pendingId == nil
        layout()
        if m.state == "pending" && hold > 0 {
            let shrink = CABasicAnimation(keyPath: "bounds.size.width")
            shrink.fromValue = width
            shrink.toValue = 0
            shrink.duration = hold
            bar.add(shrink, forKey: "hold")
        }
        panel.orderFrontRegardless()
        if seconds > 0 {
            hideTimer = Timer.scheduledTimer(withTimeInterval: seconds, repeats: false) { [weak self] _ in
                self?.panel.orderOut(nil)
            }
        }
    }

    private func layout() {
        let inner = width - 2 * pad
        let labelH = ceil(label.intrinsicContentSize.height)
        var bodyH: CGFloat = 0
        if !body.stringValue.isEmpty {
            body.preferredMaxLayoutWidth = inner
            bodyH = ceil(body.intrinsicContentSize.height)
        }
        let height = pad + labelH + (bodyH > 0 ? 4 + bodyH : 0) + pad
        body.frame = NSRect(x: pad, y: pad, width: inner, height: bodyH)
        label.frame = NSRect(x: pad, y: height - pad - labelH, width: inner, height: labelH)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        // Model width 0: the bar is only visible while the countdown animation runs.
        bar.bounds = CGRect(x: 0, y: 0, width: 0, height: 3)
        bar.position = .zero
        CATransaction.commit()
        // The screen you are working on: the one with the mouse pointer.
        let mouse = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { NSMouseInRect(mouse, $0.frame, false) })
            ?? NSScreen.main else { return }
        let area = screen.visibleFrame
        panel.setFrame(NSRect(x: area.midX - width / 2, y: area.maxY - height - 8, width: width, height: height),
                       display: true)
    }
}

func say(_ line: String) {
    print(line)
    fflush(stdout)
}

/// The push-to-talk key, held while you talk.
enum HotKey {
    static let modifiers = ["control": controlKey, "option": optionKey, "shift": shiftKey, "command": cmdKey]
    static let keys: [String: Int] = [
        "space": kVK_Space, "return": kVK_Return, "tab": kVK_Tab, "escape": kVK_Escape,
        "a": kVK_ANSI_A, "b": kVK_ANSI_B, "c": kVK_ANSI_C, "d": kVK_ANSI_D, "e": kVK_ANSI_E, "f": kVK_ANSI_F,
        "g": kVK_ANSI_G, "h": kVK_ANSI_H, "i": kVK_ANSI_I, "j": kVK_ANSI_J, "k": kVK_ANSI_K, "l": kVK_ANSI_L,
        "m": kVK_ANSI_M, "n": kVK_ANSI_N, "o": kVK_ANSI_O, "p": kVK_ANSI_P, "q": kVK_ANSI_Q, "r": kVK_ANSI_R,
        "s": kVK_ANSI_S, "t": kVK_ANSI_T, "u": kVK_ANSI_U, "v": kVK_ANSI_V, "w": kVK_ANSI_W, "x": kVK_ANSI_X,
        "y": kVK_ANSI_Y, "z": kVK_ANSI_Z,
        "f1": kVK_F1, "f2": kVK_F2, "f3": kVK_F3, "f4": kVK_F4, "f5": kVK_F5, "f6": kVK_F6, "f7": kVK_F7,
        "f8": kVK_F8, "f9": kVK_F9, "f10": kVK_F10, "f11": kVK_F11, "f12": kVK_F12, "f13": kVK_F13,
        "f14": kVK_F14, "f15": kVK_F15, "f16": kVK_F16, "f17": kVK_F17, "f18": kVK_F18, "f19": kVK_F19, "f20": kVK_F20,
    ]
    private static var reference: EventHotKeyRef?

    static func reserve(_ text: String) {
        let parts = text.split(separator: "+").map(String.init)
        guard reference == nil, let last = parts.last, let key = keys[last], parts.dropLast().allSatisfy({ modifiers[$0] != nil }) else { return say("hotkey unknown") }
        var types = [kEventHotKeyPressed, kEventHotKeyReleased].map { EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32($0)) }
        InstallEventHandler(GetApplicationEventTarget(), { _, event, _ in
            say(GetEventKind(event) == UInt32(kEventHotKeyPressed) ? "down" : "up")
            return noErr
        }, types.count, &types, nil, nil)
        let flags = parts.dropLast().reduce(0) { $0 | modifiers[$1]! }
        let status = RegisterEventHotKey(UInt32(key), UInt32(flags), EventHotKeyID(signature: 0x5155_434B, id: 1),
                                         GetApplicationEventTarget(), OptionBits(kEventHotKeyExclusive), &reference)
        say(status == noErr ? "hotkey ok" : "hotkey taken")
    }
}

/// Started from a terminal that is in front, macOS makes a new accessory app the active one, and your typing
/// would stop reaching the terminal. So launch as an app that cannot be active, become an accessory (which may
/// show windows) only after launch, and hand the focus back if macOS activates it anyway.
final class Quiet: NSObject, NSApplicationDelegate {
    let before = NSWorkspace.shared.frontmostApplication
    func applicationDidFinishLaunching(_ n: Notification) {
        NSApp.setActivationPolicy(.accessory)
        print("ready")
        fflush(stdout)
    }
    func applicationDidBecomeActive(_ n: Notification) {
        if let before, before != .current { before.activate() } else { NSApp.deactivate() }
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let quiet = Quiet()
app.delegate = quiet
let strip = Strip()

Thread.detachNewThread {
    while let line = readLine() {
        guard let m = try? JSONDecoder().decode(Message.self, from: Data(line.utf8)) else { continue }
        DispatchQueue.main.async { m.state == "hotkey" ? HotKey.reserve(m.text ?? "") : strip.show(m) }
    }
    exit(0)
}
app.run()
