// The printer page in WebKit, as OrcaSlicer on a Mac shows it: Sport is pressed after the camera's
// address has changed nine times or so. For scripts/webkit_check.sh.
// page <port> ok|hang [picture.png]: exit 0 when all is as it should be.
import AppKit
import WebKit

let port = CommandLine.arguments[1], hang = CommandLine.arguments[2] == "hang"
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let size = NSRect(x: 0, y: 0, width: 1300, height: 800)
let window = NSWindow(contentRect: size, styleMask: [], backing: .buffered, defer: false)
let settings = WKWebViewConfiguration()
settings.websiteDataStore = .nonPersistent()
let view = WKWebView(frame: size, configuration: settings)
window.contentView = view

let look = """
(function () {
  var $ = function (id) { return document.getElementById(id); }, f = document.querySelector("#cam iframe");
  var i = f && f.contentDocument.querySelector("img");
  return [$("speed-sport").getAttribute("aria-pressed"), $("stop").disabled ? "stop off" : "stop on",
          i && i.naturalWidth > 0 ? "video" : "no video", $("message").textContent].join("|");
})()
"""
func at(_ seconds: Double, _ what: @escaping () -> Void) {
    DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: what)
}
view.load(URLRequest(url: URL(string: "http://127.0.0.1:\(port)/api/anycubic/octoprint")!))
at(17) { view.evaluateJavaScript("document.getElementById('speed-sport').click()") }
at(24) {
    view.evaluateJavaScript(look) { found, _ in
        let page = found as? String ?? "no page"
        let data = try? Data(contentsOf: URL(string: "http://127.0.0.1:\(port)/seen")!)
        let seen = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } ?? [:]
        let peak = seen["peak"] as? Int ?? 99, streams = seen["streams"] as? Int ?? 0
        let posts = (seen["posts"] as? [Any])?.count ?? 0
        let want = hang ? "false|stop on|video|Home Assistant did not answer in time. Check the printer before you press it again."
                        : "true|stop on|video|"
        let good = page == want && peak <= 3 && streams >= 6 && posts == 1
        print(good ? "OK" : "FAIL", hang ? "hang" : "ok", page, "streams", streams, "at once", peak, "posts", posts)
        view.takeSnapshot(with: nil) { picture, _ in
            if CommandLine.arguments.count > 3, let tiff = picture?.tiffRepresentation,
               let png = NSBitmapImageRep(data: tiff)?.representation(using: .png, properties: [:]) {
                try? png.write(to: URL(fileURLWithPath: CommandLine.arguments[3]))
            }
            exit(good ? 0 : 1)
        }
    }
}
app.run()
