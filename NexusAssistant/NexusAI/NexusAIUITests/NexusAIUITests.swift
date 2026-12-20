import XCTest

final class NexusAIUITests: XCTestCase {
    override func setUpWithError() throws {
        continueAfterFailure = false
    }

    /// End-to-end: requires the configured Ollama server to be reachable.
    @MainActor
    func testSendMessageStreamsReply() throws {
        let app = XCUIApplication()
        app.launch()

        let input = app.textFields["Message Nexus"]
        XCTAssertTrue(input.waitForExistence(timeout: 10))
        input.tap()
        input.typeText("Reply with a short markdown list of three fruits, then a one-line python code block printing hello.")
        app.buttons["Send"].tap()

        // The Regenerate button only appears once a reply has finished streaming.
        XCTAssertTrue(app.buttons["Regenerate"].waitForExistence(timeout: 120))

        let screenshot = XCTAttachment(screenshot: app.screenshot())
        screenshot.name = "chat-reply"
        screenshot.lifetime = .keepAlways
        add(screenshot)
    }
}
