import Foundation
#if canImport(FoundationNetworking)
import FoundationNetworking
#endif

/// Sends calls with `URLSession` to one fixed host. It keeps no cookies and no answers on the phone.
public struct URLSessionTransport: SessionTransport {
    private let baseURL: URL
    private let session: URLSession

    public init(baseURL: URL) {
        self.baseURL = baseURL
        let configuration = URLSessionConfiguration.ephemeral
        configuration.urlCache = nil
        configuration.httpCookieStorage = nil
        session = URLSession(configuration: configuration, delegate: RedirectRefusal(), delegateQueue: nil)
    }

    public func send(_ request: SessionRequest) async throws -> SessionResponse {
        let (body, response) = try await session.data(for: Self.urlRequest(request, baseURL: baseURL))
        guard let response = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        return SessionResponse(status: response.statusCode, body: body)
    }

    static func urlRequest(_ request: SessionRequest, baseURL: URL) throws -> URLRequest {
        let url = try url(of: request, baseURL: baseURL)
        var result = URLRequest(url: url, timeoutInterval: request.timeout)
        result.httpMethod = request.method
        result.httpBody = request.body
        if request.body != nil { result.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        for (name, value) in request.headers { result.setValue(value, forHTTPHeaderField: name) }
        return result
    }

    private static func url(of request: SessionRequest, baseURL: URL) throws -> URL {
        if request.method == "GET", request.headers.isEmpty, request.body == nil,
            let url = URL(string: request.path), url.scheme == "https", url.host != nil {
            return url
        }
        // The host of the result must stay the host of the app, because the request can hold a token.
        guard request.path.hasPrefix("/"), let url = URL(string: baseURL.absoluteString + request.path),
            url.host == baseURL.host
        else { throw URLError(.badURL) }
        return url
    }
}

/// Follows no redirect, so that a token never goes to another host.
private final class RedirectRefusal: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession,
        task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest,
        completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}
