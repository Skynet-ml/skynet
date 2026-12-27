import Foundation
import Sentry

/// Sends crash reports to Sentry. All other functions of Sentry are off.
///
/// These functions are not on the main actor, because Sentry calls the filter on a background thread.
enum CrashReporter {
    private static let configuration = TelemetryConfiguration(info: Bundle.main.infoDictionary ?? [:])

    static func start() {
        guard let configuration else { return }
        SentrySDK.start { options in
            options.dsn = configuration.dsn
            options.environment = configuration.environment
            options.beforeSend = { filtered($0) }
            options.sendDefaultPii = false
            options.attachScreenshot = false
            options.attachViewHierarchy = false
            options.maxBreadcrumbs = 0
            options.enableAutoBreadcrumbTracking = false
            options.enableNetworkBreadcrumbs = false
            // Swizzling reads requests, files and taps.
            options.enableSwizzling = false
            options.enableNetworkTracking = false
            options.enableCaptureFailedRequests = false
            options.enableAutoPerformanceTracing = false
            options.enableAutoSessionTracking = false
            options.enableAppHangTracking = false
            options.enableWatchdogTerminationTracking = false
            options.enableMetrics = false
        }
    }

    static func crashIfTest(_ url: URL) {
        if let configuration, configuration.isTestCrash(url) { SentrySDK.crash() }
    }

    /// Makes a new event and copies only the allowed parts. A field that a later Sentry version adds stays out.
    static func filtered(_ event: Event) -> Event {
        let clean = Event(level: event.level)
        clean.eventId = event.eventId
        clean.timestamp = event.timestamp
        clean.platform = event.platform
        clean.releaseName = event.releaseName
        clean.dist = event.dist
        clean.environment = event.environment
        clean.sdk = event.sdk
        clean.debugMeta = event.debugMeta
        clean.context = event.context.map(CrashReportFilter.contexts)
        clean.exceptions = event.exceptions?.map(filtered)
        clean.threads = event.threads?.map(filtered)
        return clean
    }

    private static func filtered(_ exception: Exception) -> Exception {
        let clean = Exception(value: nil, type: CrashReportFilter.typeName(exception.type))
        clean.threadId = exception.threadId
        clean.stacktrace = exception.stacktrace.map(filtered)
        if let mechanism = exception.mechanism {
            clean.mechanism = Mechanism(type: CrashReportFilter.typeName(mechanism.type))
            clean.mechanism?.handled = mechanism.handled
        }
        return clean
    }

    private static func filtered(_ thread: SentryThread) -> SentryThread {
        let clean = SentryThread(threadId: thread.threadId)
        clean.crashed = thread.crashed
        clean.current = thread.current
        clean.isMain = thread.isMain
        clean.stacktrace = thread.stacktrace.map(filtered)
        return clean
    }

    /// Drops the registers: Swift keeps a text of 15 bytes or less in two of them.
    private static func filtered(_ stacktrace: SentryStacktrace) -> SentryStacktrace {
        SentryStacktrace(frames: stacktrace.frames.map(filtered), registers: [:])
    }

    private static func filtered(_ frame: Frame) -> Frame {
        let clean = Frame()
        clean.symbolAddress = frame.symbolAddress
        clean.instructionAddress = frame.instructionAddress
        clean.imageAddress = frame.imageAddress
        clean.function = frame.function
        clean.package = frame.package
        clean.platform = frame.platform
        clean.inApp = frame.inApp
        return clean
    }
}

#if DEBUG
extension CrashReporter {
    /// Returns what leaves the phone for a crash with `text` in each field that can hold text of the user.
    ///
    /// It is here and not in the tests, because a test target that imports Sentry can link a second copy of it.
    static func filteredSample(text: String) -> [String: Any] {
        let frame = Frame()
        frame.function = "sendMessage()"
        frame.instructionAddress = "0x1000"
        frame.contextLine = text
        frame.preContext = [text]
        frame.postContext = [text]
        frame.vars = ["text": text]
        let stacktrace = SentryStacktrace(frames: [frame], registers: ["x0": text])

        let exception = Exception(value: text, type: text)
        exception.module = text
        exception.stacktrace = stacktrace
        let mechanism = Mechanism(type: "mach")
        mechanism.desc = text
        mechanism.data = ["text": text]
        exception.mechanism = mechanism

        let thread = SentryThread(threadId: 0)
        thread.name = text
        thread.stacktrace = stacktrace

        let event = Event(level: .fatal)
        event.releaseName = "com.skynetml.ios@1.0.0+1"
        event.message = SentryMessage(formatted: text)
        event.logger = text
        event.serverName = text
        event.transaction = text
        event.tags = ["text": text]
        event.extra = ["text": text]
        event.modules = ["text": text]
        event.fingerprint = [text]
        event.user = User(userId: text)
        event.user?.email = text
        event.context = ["app": ["app_version": "1.0.0", "view_names": [text]], "user info": ["text": text]]
        let breadcrumb = Breadcrumb(level: .info, category: text)
        breadcrumb.message = text
        event.breadcrumbs = [breadcrumb]
        let request = SentryRequest()
        request.url = text
        request.headers = ["Authorization": text]
        event.request = request
        event.exceptions = [exception]
        event.threads = [thread]
        return filtered(event).serialize()
    }
}
#endif
