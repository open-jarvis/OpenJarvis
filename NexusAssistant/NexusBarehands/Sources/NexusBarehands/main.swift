import AppKit
import WebKit
import AVFoundation

let app = NSApplication.shared
app.setActivationPolicy(.regular)

// Request camera permission
AVCaptureDevice.requestAccess(for: .video) { _ in }

// Window
let window = NSWindow(
    contentRect: NSRect(x: 0, y: 0, width: 1440, height: 900),
    styleMask: [.titled, .closable, .resizable, .fullSizeContentView],
    backing: .buffered,
    defer: false
)
window.title = "Nexus Barehands"
window.center()
window.titlebarAppearsTransparent = true

// Web view with JS bridge for clipboard and file operations
let config = WKWebViewConfiguration()
config.preferences.javaScriptCanOpenWindowsAutomatically = true
config.preferences.setValue(true, forKey: "allowFileAccessFromFileURLs")

let bridge = Bridge()
config.userContentController.add(bridge, name: "nexus")

let webView = WKWebView(frame: window.contentView!.frame, configuration: config)
webView.autoresizingMask = [.width, .height]
window.contentView?.addSubview(webView)

// JavaScript bridge handler
bridge.handler = { (method, args) in
    switch method {
    case "saveFile":
        if let dataUrl = args[0] as? String {
            bridge.saveFromDataURL(dataUrl)
        }
    case "showDialog":
        if let msg = args[0] as? String {
            bridge.showToast(msg)
        }
    default:
        break
    }
}

let url = URL(string: "http://127.0.0.1:8794/stage.html")!
webView.load(URLRequest(url: url))

window.makeKeyAndOrderFront(nil)
app.activate(ignoringOtherApps: true)
app.run()

// Bridge class for JS <-> Swift communication
class Bridge: NSObject, WKScriptMessageHandler {
    var handler: ((String, [Any]) -> Void)?

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        if let body = message.body as? [String: Any],
           let method = body["method"] as? String,
           let args = body["args"] as? [Any] {
            handler?(method, args)
        }
    }

    func saveFromDataURL(_ dataUrl: String) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "drawing-\(Date().timeIntervalSince1970).png"
        panel.allowedFileTypes = ["png"]

        if panel.runModal() == .OK, let url = panel.url {
            do {
                // Extract base64 from data URL
                if let range = dataUrl.range(of: ",") {
                    let base64 = String(dataUrl[range.upperBound...])
                    if let data = Data(base64Encoded: base64) {
                        try data.write(to: url)
                        showToast("Saved to \(url.lastPathComponent)")
                    }
                }
            } catch {
                showToast("Failed to save: \(error.localizedDescription)")
            }
        }
    }

    func showToast(_ msg: String) {
        // Simple notification via window title flash
        let panel = NSPanel(
            contentRect: NSRect(x: 0, y: 0, width: 300, height: 40),
            styleMask: [.borderless],
            backing: .buffered,
            defer: false
        )
        panel.level = .floating
        panel.isMovable = false
        panel.backgroundColor = NSColor.black.withAlphaComponent(0.8)

        let label = NSTextField(labelWithAttributedString: NSAttributedString(
            string: msg,
            attributes: [
                .foregroundColor: NSColor.white,
                .font: NSFont.systemFont(ofSize: 13)
            ]
        ))
        label.frame = NSRect(x: 10, y: 5, width: 280, height: 30)
        panel.contentView?.addSubview(label)

        panel.setFrameOrigin(NSPoint(
            x: NSScreen.main!.visibleFrame.midX - 150,
            y: NSScreen.main!.visibleFrame.maxY - 60
        ))
        panel.orderFrontRegardless()

        DispatchQueue.main.asyncAfter(deadline: .now() + 2) {
            panel.close()
        }
    }
}