import Foundation
import AuthenticationServices

/// Google OAuth2 authentication service using ASWebAuthenticationSession
@MainActor
final class GoogleSignInService: NSObject, ASWebAuthenticationPresentationContextProviding {
    static let shared = GoogleSignInService()

    private var authenticationSession: ASWebAuthenticationSession?
    private var completion: ((String?, Error?) -> Void)??

    // Google OAuth client ID for NexusAssistant
    let clientID = "370216978185-4u0ggtp7lad7661ib6fuqgghq6lhatlp.apps.googleusercontent.com"
    let redirectURI = "com.googleusercontent.apps.370216978185-4u0ggtp7lad7661ib6fuqgghq6lhatlp"

    private override init() {
        super.init()
    }

    /// Start the Google Sign-In flow
    /// Returns access token on success
    func signInWithGoogle() async throws -> String {
        return try await withCheckedThrowingContinuation { continuation in
            let authURL = buildAuthURL()
            let session = ASWebAuthenticationSession(
                url: authURL,
                callbackURLScheme: "com.googleusercontent.apps"
            ) { callbackURL, error in
                if let error = error {
                    continuation.resume(throwing: error)
                    return
                }

                if let callbackURL = callbackURL,
                   let components = URLComponents(url: callbackURL, resolvingAgainstBaseURL: true),
                   let queryItems = components.queryItems {
                    if let code = queryItems.first(where: { $0.name == "code" })?.value {
                        // Exchange code for token
                        Task {
                            do {
                                let token = try await self.exchangeCodeForToken(code: code)
                                continuation.resume(returning: token)
                            } catch {
                                continuation.resume(throwing: error)
                            }
                        }
                    } else {
                        continuation.resume(throwing: NSError(domain: "GoogleSignIn", code: -1, userInfo: [NSLocalizedDescriptionKey: "No authorization code received"]))
                    }
                } else {
                    continuation.resume(throwing: NSError(domain: "GoogleSignIn", code: -2, userInfo: [NSLocalizedDescriptionKey: "Authentication cancelled"]))
                }
            }

            session.presentationContextProvider = self
            session.start()
            self.authenticationSession = session
        }
    }

    /// Sign out and clear tokens
    func signOut() {
        try? removeCachedToken()
    }

    /// Check if user is signed in
    func isSignedIn() -> Bool {
        return cachedAccessToken != nil
    }

    /// Get cached access token
    func getAccessToken() -> String? {
        return cachedAccessToken
    }

    // MARK: - Private

    private func buildAuthURL() -> URL {
        let scope = "email profile https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.send https://www.googleapis.com/auth/drive"
        let components = [
            "response_type=code",
            "client_id=\(clientID)",
            "redirect_uri=\(redirectURI)",
            "scope=\(scope.urlEncoded())",
            "access_type=offline"
        ]
        let query = components.joined(separator: "&")
        let urlString = "https://accounts.google.com/o/oauth2/v2/auth?\(query)"
        return URL(string: urlString)!
    }

    private func exchangeCodeForToken(code: String) async throws -> String {
        let tokenURL = URL(string: "https://oauth2.googleapis.com/token")!
        var request = URLRequest(url: tokenURL)
        request.httpMethod = "POST"

        let body = [
            "code": code,
            "client_id": clientID,
            "redirect_uri": redirectURI,
            "grant_type": "authorization_code"
        ]

        request.httpBody = body.map { "\($0)=\($1)" }.joined(separator: "&").data(using: .utf8)
        request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")

        let (data, _) = try await URLSession.shared.data(for: request)
        let json = try JSONSerialization.jsonObject(with: data) as? [String: Any]

        guard let token = json?["access_token"] as? String else {
            throw NSError(domain: "GoogleSignIn", code: -3, userInfo: [NSLocalizedDescriptionKey: "Failed to exchange code for token"])
        }

        try writeCachedToken(token: token)
        return token
    }

    private func writeCachedToken(token: String) throws {
        try token.write(to: tokenFileURL, atomically: true, encoding: .utf8)
    }

    private func removeCachedToken() throws {
        try FileManager.default.removeItem(at: tokenFileURL)
    }

    private var cachedAccessToken: String? {
        do {
            return try String(contentsOf: tokenFileURL, encoding: .utf8)
        } catch {
            return nil
        }
    }

    private var tokenFileURL: URL {
        let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        let dir = caches.appendingPathComponent("nexus")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("google_access_token")
    }

    // MARK: - ASWebAuthenticationPresentationContextProviding

    func presentationAnchor(for session: ASWebAuthenticationSession) -> ASPresentationAnchor {
        // On iOS, return the main window
        if let window = UIApplication.shared.windows.first(where: { $0.isKeyWindow }) {
            return window
        }
        return ASPresentationAnchor()
    }
}

// String URL encoding
extension String {
    func urlEncoded() -> String {
        return addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? self
    }
}