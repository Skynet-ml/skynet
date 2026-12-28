import Testing

@testable import SkynetCore

struct RouteChooserTests {
    static let home = ComputerAddress(host: "192.168.1.5", port: 47100)!
    static let office = ComputerAddress(host: "10.0.0.7", port: 47100)!
    static let tailscale = ComputerAddress(host: "100.101.102.103", port: 47100)!

    /// Does the actions as the relay does, but only writes them down.
    private struct Run {
        var chooser: RouteChooser
        var open: [Int: RouteTarget] = [:]
        var opened: [RouteTarget] = []
        var timers: [RouteChooser.Timer: Duration] = [:]
        var last: [RouteChooser.Action] = []

        init(_ addresses: [ComputerAddress], lastGood: [String: ComputerAddress] = [:], random: Double = 0) {
            chooser = RouteChooser(lastGood: lastGood, random: { random })
            send(.addresses(addresses))
        }

        mutating func send(_ event: RouteChooser.Event) {
            if case .timer(let timer) = event { timers[timer] = nil }
            last = chooser.handle(event)
            for action in last {
                switch action {
                case .open(let link):
                    open[link.id] = link.target
                    opened.append(link.target)
                case .drain(let id), .close(let id): open[id] = nil
                case .schedule(let timer, let delay): timers[timer] = delay
                case .cancel(let timer): timers[timer] = nil
                case .use, .retry, .probe: break
                }
            }
        }

        func id(_ target: RouteTarget) -> Int { open.filter { $0.value == target }.keys.max() ?? -1 }
        mutating func works(_ target: RouteTarget) { send(.opened(id(target))) }
        mutating func fails(_ target: RouteTarget) {
            let id = id(target)
            if target != .server { open[id] = nil }
            send(.failed(id))
        }
        var active: RouteTarget? { chooser.active?.target }
    }

    @Test func theServerStartsWithTheFirstDirectTry() {
        var run = Run([Self.home])
        run.send(.start)
        #expect(run.opened == [.server, .computer(Self.home)])
        #expect(run.timers == [.attempt: .seconds(2)])
    }

    @Test func theOrderIsLastGoodThenLocalThenPrivate() {
        var run = Run([Self.tailscale, Self.home, Self.office], lastGood: ["wifi": Self.office])
        run.send(.networkChanged("wifi"))
        run.send(.start)
        run.send(.timer(.attempt))
        run.send(.timer(.attempt))
        run.send(.timer(.attempt))
        #expect(run.opened == [
            .server, .computer(Self.office), .computer(Self.home), .computer(Self.tailscale),
        ])
        #expect(Array(run.open.values) == [.server])
    }

    @Test func aPrivateNetworkThatWorkedLastComesFirst() {
        var run = Run([Self.home, Self.tailscale], lastGood: ["lte": Self.tailscale])
        run.send(.networkChanged("lte"))
        run.send(.start)
        #expect(run.opened == [.server, .computer(Self.tailscale)])
    }

    @Test func anotherNetworkHasItsOwnLastGoodRoute() {
        var run = Run([Self.home, Self.office])
        run.send(.networkChanged("a"))
        run.send(.start)
        run.fails(.computer(Self.home))
        run.works(.computer(Self.office))
        #expect(run.chooser.lastGood == ["a": Self.office])
        run.send(.networkChanged("b"))
        run.fails(.computer(Self.office))
        #expect(run.opened.last == .computer(Self.home))
        run.send(.networkChanged("a"))
        #expect(run.opened.last == .computer(Self.office))
    }

    @Test func aDirectRouteReplacesTheServer() {
        var run = Run([Self.home])
        run.send(.start)
        let server = run.id(.server)
        run.works(.server)
        #expect(run.active == .server)
        let direct = run.id(.computer(Self.home))
        run.works(.computer(Self.home))
        #expect(run.active == .computer(Self.home))
        // The new route carries the messages before the old one closes.
        #expect(run.last.firstIndex(of: .use(direct))! < run.last.firstIndex(of: .drain(server))!)
        #expect(run.timers == [.settled: .seconds(30), .stable: .seconds(300)])
    }

    @Test func bothRoutesOpenInEachOrder() {
        for serverFirst in [true, false] {
            var run = Run([Self.home])
            run.send(.start)
            let server = run.id(.server)
            let direct = run.id(.computer(Self.home))
            run.send(.opened(serverFirst ? server : direct))
            run.send(.opened(serverFirst ? direct : server))
            #expect(run.active == .computer(Self.home))
            #expect(Array(run.open.values) == [.computer(Self.home)])
        }
    }

    @Test func aLateAnswerOfAnOldTryChangesNothing() {
        var run = Run([Self.home, Self.office])
        run.send(.start)
        let old = run.id(.computer(Self.home))
        run.send(.timer(.attempt))
        run.send(.opened(old))
        #expect(run.last.isEmpty)
        run.send(.failed(old))
        #expect(run.last.isEmpty)
        #expect(run.active == nil)
    }

    @Test func onTheServerRouteTheNextTryIsAfter60Seconds() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.server)
        for _ in 0..<3 {
            run.fails(.computer(Self.home))
            #expect(run.timers == [.search: .seconds(60)])
            run.send(.timer(.search))
            #expect(run.opened.last == .computer(Self.home))
        }
    }

    @Test func withNoRouteTheDelayGrowsFrom1To300Seconds() {
        for (random, expected) in [(0.0, [1, 2, 4, 8, 16, 32, 64, 128, 150, 150]),
                                   (1.0, [2, 4, 8, 16, 32, 64, 128, 256, 300, 300])] {
            var run = Run([Self.home], random: random)
            run.send(.start)
            run.fails(.server)
            var delays: [Duration] = []
            for _ in expected {
                run.fails(.computer(Self.home))
                delays.append(run.timers[.search]!)
                run.send(.timer(.search))
            }
            #expect(delays == expected.map { .seconds($0) })
        }
    }

    @Test func aServerThatComesBackEndsALongDelay() {
        var run = Run([Self.home])
        run.send(.start)
        for _ in 0..<8 {
            run.fails(.computer(Self.home))
            run.send(.timer(.search))
        }
        run.fails(.computer(Self.home))
        #expect(run.timers[.search]! > .seconds(60))
        run.works(.server)
        #expect(run.timers[.search] == .seconds(60))
    }

    @Test func aLostServerTestsTheDirectRouteAtOnce() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.server)
        run.fails(.computer(Self.home))
        run.fails(.server)
        #expect(run.opened == [.server, .computer(Self.home), .computer(Self.home)])
        // The server client tries again by itself. Its next failures start nothing.
        run.fails(.server)
        #expect(run.last.isEmpty)
    }

    @Test func aNetworkChangeAndAnOpenedAppTestAtOnceAndResetTheDelay() {
        for event in [RouteChooser.Event.start, .networkChanged("new")] {
            var run = Run([Self.home])
            run.send(.start)
            for _ in 0..<6 {
                run.fails(.computer(Self.home))
                run.send(.timer(.search))
            }
            run.fails(.computer(Self.home))
            let count = run.opened.count
            run.send(event)
            #expect(run.last.contains(.retry(run.id(.server), isNewNetwork: false)))
            #expect(run.opened.count == count + 1)
            run.fails(.computer(Self.home))
            #expect(run.timers == [.search: .seconds(1)])
        }
    }

    @Test func theSameNetworkTwiceIsNoChange() {
        var run = Run([Self.home])
        run.send(.networkChanged("a"))
        run.send(.start)
        run.send(.networkChanged("a"))
        #expect(run.last.isEmpty)
    }

    @Test func aNetworkChangeProbesTheDirectRouteAndKeepsItWhileItAnswers() {
        for event in [RouteChooser.Event.start, .networkChanged("lte")] {
            var run = Run([Self.home, Self.tailscale])
            run.send(.networkChanged("wifi"))
            run.send(.start)
            run.works(.computer(Self.home))
            let old = run.id(.computer(Self.home))
            run.send(event)
            #expect(run.last.contains(.probe(old)))
            #expect(run.active == .computer(Self.home))
            if case .start = event { continue }
            // The server opens at the same time, but it only stands by.
            run.works(.server)
            #expect(run.active == .computer(Self.home))
            // The probe got no answer.
            run.send(.failed(old))
            #expect(run.active == .server)
        }
    }

    @Test func aDirectRouteThatDropsSoonWaitsFiveMinutes() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.server)
        run.works(.computer(Self.home))
        run.fails(.computer(Self.home))
        #expect(run.open.values.contains(.server))
        run.works(.server)
        #expect(run.timers == [.search: .seconds(300)])
        // An opened app does not end the wait, and does not start it again.
        let count = run.opened.count
        run.send(.start)
        run.works(.server)
        #expect(run.last.isEmpty)
        run.send(.background)
        run.send(.start)
        #expect(run.timers == [.search: .seconds(300)])
        #expect(!run.opened.dropFirst(count).contains(.computer(Self.home)))
        // Another network does.
        run.send(.networkChanged("other"))
        #expect(run.opened.last == .computer(Self.home))
    }

    @Test(arguments: [RouteChooser.Event.start, .foreground])
    func withNoServerARouteThatDropsSoonIsTriedAgain(event: RouteChooser.Event) {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.fails(.computer(Self.home))
        #expect(run.timers == [.search: .seconds(1)])
        run.send(.timer(.search))
        run.works(.computer(Self.home))
        run.fails(.computer(Self.home))
        #expect(run.timers == [.search: .seconds(2)])
        // An opened app and "Try again" do not wait, and the delay starts again.
        let count = run.opened.count
        run.send(event)
        #expect(run.opened.dropFirst(count) == [.computer(Self.home)])
        run.send(.timer(.attempt))
        #expect(run.timers == [.search: .seconds(1)])
    }

    @Test func aLostServerEndsTheFiveMinutes() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.fails(.computer(Self.home))
        run.works(.server)
        #expect(run.timers == [.search: .seconds(300)])
        run.fails(.server)
        #expect(run.opened.last == .computer(Self.home))
        #expect(run.timers == [.attempt: .seconds(2)])
        run.send(.timer(.attempt))
        #expect(run.timers == [.search: .seconds(2)])
    }

    @Test func aDirectRouteThatWasSettledIsTriedSoonAgain() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.send(.timer(.settled))
        run.fails(.computer(Self.home))
        #expect(run.timers == [.search: .seconds(1)])
        run.send(.timer(.search))
        #expect(run.opened.last == .computer(Self.home))
    }

    @Test func aCommandCanOpenTheServerNextToTheDirectRoute() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.send(.needServer)
        #expect(run.opened.last == .server)
        run.works(.server)
        #expect(run.active == .computer(Self.home))
        run.fails(.server)
        #expect(run.active == .computer(Self.home))
    }

    @Test func aStaleListLeavesTheDirectRoute() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.send(.serverNeeded(run.id(.computer(Self.home))))
        #expect(run.active == nil)
        run.works(.server)
        #expect(run.active == .server)
        #expect(run.timers == [.search: .seconds(300)])
    }

    @Test func aNetworkThatChangesFastLeavesOneTryOpen() {
        var run = Run([Self.home, Self.tailscale])
        run.send(.start)
        for number in 0..<50 { run.send(.networkChanged("\(number % 3)")) }
        #expect(Set(run.open.values) == [.server, .computer(Self.home)])
        #expect(run.open.count == 2)
        #expect(run.timers == [.attempt: .seconds(2)])
    }

    @Test func theBackgroundClosesTheDirectRouteAndAllTimers() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.send(.background)
        #expect(run.open.isEmpty)
        #expect(run.timers.isEmpty)
        #expect(run.active == nil)
        run.send(.networkChanged("other"))
        #expect(run.last.isEmpty)
        run.send(.start)
        #expect(Set(run.open.values) == [.server, .computer(Self.home)])
    }

    @Test func turningTheDirectRouteOffClosesItAtOnce() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.computer(Self.home))
        run.send(.addresses([]))
        #expect(Array(run.open.values) == [.server])
        run.works(.server)
        #expect(run.timers.isEmpty)
        run.send(.addresses([Self.home]))
        #expect(run.opened.last == .computer(Self.home))
    }

    @Test func turningItOffDuringATryEndsTheTry() {
        var run = Run([Self.home, Self.office])
        run.send(.start)
        run.send(.addresses([]))
        #expect(Array(run.open.values) == [.server])
        #expect(run.timers.isEmpty)
        #expect(!run.chooser.isSearching)
    }

    @Test func stopClosesEverything() {
        var run = Run([Self.home])
        run.send(.start)
        run.works(.server)
        run.send(.stop)
        #expect(run.open.isEmpty)
        #expect(run.timers.isEmpty)
        #expect(run.active == nil)
    }

    @Test func onlyPrivateAddressesAreValid() {
        for host in ["10.1.2.3", "172.16.0.1", "172.31.255.1", "192.168.0.9"] {
            #expect(ComputerAddress(host: host, port: 1)?.kind == .direct)
        }
        #expect(ComputerAddress(host: "100.64.0.1", port: 1)?.kind == .privateNetwork)
        for host in ["8.8.8.8", "172.32.0.1", "100.128.0.1", "127.0.0.1", "0.0.0.0", "192.168.1", "192.168.1.5.6",
                     "192.168.1.05", "192.168.1.5/x", "studio.local", "::1", ""] {
            #expect(ComputerAddress(host: host, port: 1) == nil, "\(host)")
        }
        #expect(ComputerAddress(host: "10.0.0.1", port: 0) == nil)
    }
}
