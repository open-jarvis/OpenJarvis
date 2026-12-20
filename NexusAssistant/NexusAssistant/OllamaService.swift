//
//  OllamaService.swift
//  NexusAssistant
//
//  Created by Bryan Wills on 11/28/26.
//


import Foundation

class OllamaService {
    let serverURL: String
    
    init(serverURL: String) {
        self.serverURL = serverURL
    }
    
    func chat(prompt: String, model: String = "llama3.1:8b-instruct-q4_K_M") async throws -> String {
        let url = URL(string: "\(serverURL)/api/chat")!
        let body: [String: Any] = [
            "model": model,
            "messages": [["role": "user", "content": prompt]],
            "stream": false
        ]
        
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        
        let (data, _) = try await URLSession.shared.data(for: request)
        let json = try JSONSerialization.jsonObject(with: data, options: [])
        
        if let dict = json as? [String: Any],
           let message = dict["message"] as? [String: Any],
           let content = message["content"] as? String {
            return content
        }
        
        // Fallback: try to extract a top-level "content" or return empty string
        if let dict = json as? [String: Any], let content = dict["content"] as? String {
            return content
        }
        
        return ""
    }
}
