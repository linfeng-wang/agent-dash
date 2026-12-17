// The Mac pop-out: a small window above every app that shows the dashboard's /window page.
// It opens when you leave the dashboard page, and stays until you close it.
import Cocoa
import WebKit

struct Target: Decodable { let url: String; let key: String }
struct Saved: Codable { var view = "expanded"; var open = true; var left: Double?; var top: Double?; var right: Double? }

let targetFile = URL(fileURLWithPath: CommandLine.arguments[1])
let savedFile = targetFile.deletingLastPathComponent().appendingPathComponent("window-state.json")
func readTarget() -> (key: String, site: URL) {
    if let target = try? JSONDecoder().decode(Target.self, from: Data(contentsOf: targetFile)),
       let site = URL(string: target.url) { return (target.key, site) }
    print("Could not read \(targetFile.path)")
    exit(0)  // trying again would not help
}
let (key, site) = readTarget()

// Never takes the keyboard, so you can keep typing in the app you are using.
final class Panel: NSPanel {
    override var canBecomeKey: Bool { false }
}

final class Page: WKWebView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

// The empty part of the top line, which moves the window.
final class Grip: NSView {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
}

func rounded(_ radius: Double) -> NSImage {
    let side = radius * 2 + 1
    let image = NSImage(size: NSSize(width: side, height: side), flipped: false) { area in
        NSBezierPath(roundedRect: area, xRadius: radius, yRadius: radius).fill()
        return true
    }
    image.capInsets = NSEdgeInsets(top: radius, left: radius, bottom: radius, right: radius)
    image.resizingMode = .stretch
    return image
}

// Tells the page where the mouse is: macOS gives no hover to a window that isn't active.
final class Content: NSView {
    var moved: (NSPoint?) -> Void = { _ in }
    override func updateTrackingAreas() {
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: .zero, options: [.activeAlways, .mouseMoved, .mouseEnteredAndExited, .inVisibleRect],
                                       owner: self))
        super.updateTrackingAreas()
    }
    override func mouseEntered(with event: NSEvent) { mouseMoved(with: event) }
    override func mouseMoved(with event: NSEvent) {
        let at = convert(event.locationInWindow, from: nil)
        moved(NSPoint(x: at.x, y: bounds.height - at.y))
    }
    override func mouseExited(with event: NSEvent) { moved(nil) }
}

final class Window: NSObject, NSApplicationDelegate, NSWindowDelegate, WKScriptMessageHandler, WKNavigationDelegate,
                    URLSessionDataDelegate {
    var saved = (try? JSONDecoder().decode(Saved.self, from: Data(contentsOf: savedFile))) ?? Saved()
    let panel = Panel(contentRect: NSRect(x: 0, y: 0, width: 296, height: 64),
                      styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    let content = Content()
    let grip = Grip()
    var page: Page!
    var session: URLSession!
    var buffer = ""
    var loaded = false
    var placing = false
    var dashboardApp: pid_t?      // the browser, while you are on the dashboard page
    var leaving: DispatchWorkItem?

    // ---- setting up
    func applicationDidFinishLaunching(_ note: Notification) {
        let settings = WKWebViewConfiguration()
        settings.userContentController.add(self, name: "dash")
        if #available(macOS 14, *) { settings.preferences.inactiveSchedulingPolicy = .none }
        page = Page(frame: content.bounds, configuration: settings)
        page.navigationDelegate = self
        page.autoresizingMask = [.width, .height]
        page.setValue(false, forKey: "drawsBackground")
        // Blurs what is behind the window. It turns solid by itself if you have
        // "Reduce transparency" on in System Settings.
        let glass = NSVisualEffectView(frame: content.bounds)
        glass.material = .popover
        glass.blendingMode = .behindWindow
        glass.state = .active
        glass.autoresizingMask = [.width, .height]
        glass.maskImage = rounded(16)
        content.addSubview(glass)
        content.addSubview(page)
        content.addSubview(grip)
        content.wantsLayer = true
        content.layer?.cornerRadius = 16
        content.layer?.masksToBounds = true
        content.moved = { [unowned self] at in
            let where_ = at.map { "{x: \($0.x), y: \($0.y)}" } ?? "null"
            page.evaluateJavaScript("pointAt(\(where_)); document.body.classList.toggle('pointed', \(at != nil))")
        }
        panel.contentView = content
        panel.delegate = self
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.level = .floating
        panel.hidesOnDeactivate = false
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary]
        place(width: 296, height: 64)

        let quiet = URLSessionConfiguration.ephemeral
        quiet.timeoutIntervalForRequest = 45   // the dashboard sends something every 20 seconds
        quiet.timeoutIntervalForResource = .greatestFiniteMagnitude
        session = URLSession(configuration: quiet, delegate: self, delegateQueue: .main)
        listen()
        load()
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(switchedApp), name: NSWorkspace.didActivateApplicationNotification, object: nil)
        NotificationCenter.default.addObserver(
            self, selector: #selector(screensChanged), name: NSApplication.didChangeScreenParametersNotification, object: nil)
        if saved.open { show() }
    }

    func load() {
        var parts = URLComponents(url: site.appendingPathComponent("window"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [URLQueryItem(name: "view", value: saved.view)]
        parts.fragment = "key=\(key)"
        page.load(URLRequest(url: parts.url!))
    }

    func save() {
        try? JSONEncoder().encode(saved).write(to: savedFile, options: .atomic)
    }

    func request(_ path: String, _ method: String = "GET") -> URLRequest {
        var request = URLRequest(url: site.appendingPathComponent(path))
        request.httpMethod = method
        request.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")
        return request
    }

    // ---- showing and placing
    func show() {
        leaving?.cancel()
        panel.orderFrontRegardless()
        if !saved.open { saved.open = true; save() }
    }

    func hide() {
        panel.orderOut(nil)
        saved.open = false
        save()
    }

    // Keeps the corner nearest the side of the screen where you put it, as the size changes.
    func place(width: Double, height: Double) {
        let corner = NSPoint(x: (saved.right ?? 0) - 10, y: (saved.top ?? 0) - 10)
        let known = saved.top != nil ? NSScreen.screens.first { $0.frame.contains(corner) } : nil
        let area = (known ?? NSScreen.main ?? NSScreen.screens[0]).visibleFrame
        let tall = min(height, area.height * 0.8)
        var x = area.maxX - width - 20
        var top = area.maxY - 20
        if known != nil, let left = saved.left, let right = saved.right, let savedTop = saved.top {
            x = (left + right) / 2 > area.midX ? right - width : left
            top = savedTop
        }
        x = min(max(x, area.minX), area.maxX - width)
        top = max(min(top, area.maxY), area.minY + tall)
        placing = true
        panel.setFrame(NSRect(x: x, y: top - tall, width: width, height: tall), display: true)
        placing = false
        panel.invalidateShadow()
        grip.frame = NSRect(x: 0, y: tall - 28, width: width - 112, height: 28)
    }

    func windowDidMove(_ note: Notification) {
        if placing { return }
        saved.left = panel.frame.minX
        saved.right = panel.frame.maxX
        saved.top = panel.frame.maxY
        save()
    }

    @objc func screensChanged() { place(width: panel.frame.width, height: panel.frame.height) }

    // ---- what the page asks for
    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, let body = message.body as? [String: Any] else { return }
        if let width = body["width"] as? Double, let height = body["height"] as? Double {
            place(width: width, height: height)
        } else if let view = body["view"] as? String {
            saved.view = view
            save()
        } else if let run = body["open"] as? String {
            open(run)
        } else if body["close"] != nil {
            hide()
        } else if body["refused"] != nil {
            say("The access key was refused. Run ./dash window to set it again.")
        }
    }

    func open(_ run: String) {
        guard let id = run.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(.init(charactersIn: "-_"))),
              let link = URL(string: "\(site.absoluteString)/#run=\(id)&from=window") else { return }
        session.dataTask(with: request("api/runs/\(run)/show", "POST")) { data, _, _ in
            let reply = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
            DispatchQueue.main.async {
                // A page you can already see has shown the run, so only bring its browser forward.
                if reply?["shown"] as? Bool == true, let app = NSWorkspace.shared.urlForApplication(toOpen: link) {
                    NSWorkspace.shared.openApplication(at: app, configuration: .init())
                } else {
                    NSWorkspace.shared.open(link)
                }
            }
        }.resume()
    }

    // ---- when you arrive at and leave the dashboard page
    func heard(_ event: String) {
        if event == "show" {
            show()
        } else if event == "here" {
            leaving?.cancel()
            dashboardApp = NSWorkspace.shared.frontmostApplication?.processIdentifier
        } else if event == "left" {
            left()
        }
    }

    func left() {
        dashboardApp = nil
        leaving?.cancel()
        // Moving between two dashboard tabs is not leaving.
        let work = DispatchWorkItem { [unowned self] in show() }
        leaving = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: work)
    }

    @objc func switchedApp(_ note: Notification) {
        let app = note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication
        if let dashboardApp, let app, app.processIdentifier != dashboardApp { left() }
    }

    // ---- staying in touch with the dashboard
    func listen() {
        buffer = ""
        session.dataTask(with: request("api/window")).resume()
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard (dataTask.response as? HTTPURLResponse)?.statusCode == 200 else { return }
        if !loaded { loaded = true; load() }
        buffer += String(decoding: data, as: UTF8.self)
        while let end = buffer.firstIndex(of: "\n") {
            heard(String(buffer[..<end]))
            buffer = String(buffer[buffer.index(after: end)...])
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [self] in listen() }
    }

    func webView(_ view: WKWebView, didFinish navigation: WKNavigation!) {
        if view.url?.host == site.host { loaded = true }
    }

    func webView(_ view: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        loaded = false   // listen() loads the page again once the dashboard answers
        say("Can't reach the dashboard. If it is on a VM, open your connection to it.")
    }

    func webViewWebContentProcessDidTerminate(_ view: WKWebView) { load() }

    func webView(_ view: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        let url = action.request.url
        let ours = url?.scheme == "about" || (url?.host == site.host && url?.port == site.port)
        decisionHandler(ours ? .allow : .cancel)
    }

    func say(_ text: String) {
        page.loadHTMLString("""
            <meta name="color-scheme" content="light dark"><style>
            body{margin:0;padding:30px 16px 14px;font:13px/1.45 -apple-system;color:#555b63}
            @media(prefers-color-scheme:dark){body{color:#b0b7be}}</style>\(text)
            """, baseURL: nil)
        place(width: 296, height: 86)
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.accessory)   // no Dock icon
let window = Window()
app.delegate = window
app.run()
