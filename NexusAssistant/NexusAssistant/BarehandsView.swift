import SwiftUI
import WebKit

struct BarehandsView: View {
    @Environment(\.dismiss) private var dismiss
    @ObservedObject var model: BarehandsModel
    
    @State private var webView = WKWebView()
    
    var body: some View {
        NavigationView {
            ZStack {
                if model.isLoading {
                    VStack {
                        ProgressView()
                        Text("Connecting to barehands...")
                    }
                }
                
                WKWebViewRepresentable(
                    configuration: WKWebViewConfiguration(),
                    url: model.url,
                    onCreated: { webview in
                        self.webView = webview
                    },
                    onLoadingChanged: { loading in
                        self.model.isLoading = loading
                    }
                )
                .ignoresSafeArea()
            }
            .navigationTitle("Barehands")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { dismiss() }
                }
            }
        }
    }
}

struct WKWebViewRepresentable: UIViewRepresentable {
    let configuration: WKWebViewConfiguration
    let url: URL
    let onCreated: (WKWebView) -> Void
    let onLoadingChanged: (Bool) -> Void
    
    func makeUIView(context: Context) -> WKWebView {
        let webView = WKWebView(frame: .zero, configuration: configuration)
        webView.navigationDelegate = context.coordinator
        onCreated(webView)
        return webView
    }
    
    func updateUIView(_ webView: WKWebView, context: Context) {
        if webView.url != url {
            webView.load(URLRequest(url: url))
        }
    }
    
    func makeCoordinator() -> Coordinator {
        Coordinator(self)
    }
    
    class Coordinator: NSObject, WKNavigationDelegate {
        let parent: WKWebViewRepresentable
        
        init(_ parent: WKWebViewRepresentable) {
            self.parent = parent
        }
        
        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            parent.onLoadingChanged(true)
        }
        
        func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
            parent.onLoadingChanged(false)
        }
    }
}
