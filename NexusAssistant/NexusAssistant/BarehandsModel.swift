import Foundation
import Combine
import WebKit

@MainActor
class BarehandsModel: ObservableObject {
    @Published var isLoading = true
    @Published var url: URL
    
    init(serverURL: String) {
        self.url = URL(string: "\(serverURL)/stage.html")!
    }
    
    func webView(
        didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let credential = URLCredential(trust: challenge.protectionSpace.serverTrust!)
        completionHandler(.useCredential, credential)
    }
}
