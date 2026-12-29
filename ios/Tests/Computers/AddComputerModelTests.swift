import Foundation
import SkynetCore
import Testing

@testable import Skynet

@MainActor
struct AddComputerModelTests {
    let world = World()

    private func makeModel(replacing id: String? = nil) -> AddComputerModel {
        AddComputerModel(services: world.services, replacing: id) { _ in try await Task.sleep(for: .seconds(60)) }
    }

    /// Brings a new model to the step where the person compares the digits.
    private func compare(_ model: AddComputerModel) async -> Task<Void, Never> {
        model.typeCode()
        let task = Task { await model.submit(" ABCD \n") }
        await eventually("digits") {
            model.step == .compare(PairingOffer(digits: "012345"))
        }
        return task
    }

    @Test func pairsAfterAllow() async {
        let model = makeModel()
        let task = await compare(model)
        #expect(world.pairing.codes == ["ABCD"])
        #expect(world.store.saved.isEmpty)
        world.pairing.allow(World.studio)
        await task.value
        #expect(model.step == .paired(World.studio))
        #expect(world.store.saved == [World.studio])
        #expect(world.pairing.cancels == 0)
    }

    @Test func asksForTheCameraOnlyInTheScanner() async {
        let model = makeModel()
        model.typeCode()
        #expect(world.camera.requests == 0)
        await model.scan()
        #expect(world.camera.requests == 1)
        #expect(model.step == .scan)
    }

    @Test func aRefusedCameraOpensTheTypedCode() async {
        world.camera.isAllowed = false
        let model = makeModel()
        await model.scan()
        #expect(model.step == .typeCode(cameraRefused: true))
    }

    @Test func aCameraAnswerAfterCancelOpensNoScanner() async {
        let gate = Gate()
        world.camera.gate = gate
        let model = makeModel()
        let scan = Task { await model.scan() }
        await gate.isReached()
        model.cancel()
        gate.open()
        await scan.value
        #expect(model.step == .explain)
    }

    @Test func theScannerCanReportACodeAgain() async {
        let model = makeModel()
        await model.scan()
        let first = Task { await model.submit("A") }
        await eventually("sent") { world.pairing.codes == ["A"] }
        await model.submit("A")
        #expect(world.pairing.codes == ["A"])
        model.cancel()
        world.pairing.fail(CancellationError())
        await first.value
    }

    @Test(arguments: [
        PairingFailure.wrongCode, .usedCode, .expired,
        .relay(.updateNeeded(.phone)), .relay(.updateNeeded(.computer)), .relay(.offline), .relay(.limit),
    ])
    func aRefusedCodeStoresNothing(_ failure: PairingFailure) async {
        if case .relay(let relay) = failure {
            world.pairing.startError = relay
        } else {
            world.pairing.startError = failure
        }
        let model = makeModel()
        model.typeCode()
        await model.submit("A")
        #expect(model.step == .failed(failure))
        #expect(world.store.saved.isEmpty)
        #expect(world.pairing.cancels == 1)
    }

    @Test(arguments: [PairingFailure.refused, .expired])
    func noAllowStoresNothing(_ failure: PairingFailure) async {
        let model = makeModel()
        let task = await compare(model)
        world.pairing.fail(failure)
        await task.value
        #expect(model.step == .failed(failure))
        #expect(world.store.saved.isEmpty)
        #expect(world.pairing.cancels == 1)
    }

    @Test func aWaitOfFiveMinutesExpires() async {
        let model = AddComputerModel(services: world.services) { duration in
            #expect(duration == .seconds(5 * 60))
        }
        model.typeCode()
        await model.submit("A")
        #expect(model.step == .failed(.expired))
        #expect(world.store.saved.isEmpty)
    }

    @Test func anAllowAfterCancelStoresNothing() async {
        let model = makeModel()
        let task = await compare(model)
        model.cancel()
        world.pairing.allow(World.studio)
        await task.value
        #expect(model.step == .explain)
        #expect(world.store.saved.isEmpty)
    }

    @Test func aPairingThatThePhoneCannotKeepFails() async {
        world.store.saveError = CocoaError(.fileWriteUnknown)
        let model = makeModel()
        let task = await compare(model)
        world.pairing.allow(World.studio)
        await task.value
        #expect(model.step == .failed(.notSaved))
        // This removes the new pairing from the server.
        #expect(world.pairing.cancels == 1)
    }

    @Test func aNewKeyReplacesTheOldPairing() async {
        world.store.saved = [SavedComputer(id: "old", name: "Studio", keys: Data())]
        let model = makeModel(replacing: "old")
        let task = await compare(model)
        world.pairing.allow(World.studio)
        await task.value
        #expect(world.store.saved == [World.studio])
    }

    @Test(arguments: [true, false])
    func aTypedCodeNeedsOneAnswerAboutTheDigits(_ isSame: Bool) async {
        world.pairing.needsConfirmation = true
        let model = makeModel()
        model.typeCode()
        let task = Task { await model.submit("ABCD") }
        let offer = PairingOffer(digits: "012345", needsConfirmation: true)
        await eventually("digits") { model.step == .compare(offer) }
        #expect(world.pairing.answers.isEmpty)
        model.confirm(isSame)
        model.confirm(!isSame)
        #expect(world.pairing.answers == [isSame])
        if isSame { world.pairing.allow(World.studio) } else { world.pairing.fail(RemoteControlError.digitsNotConfirmed) }
        await task.value
        #expect(model.step == (isSame ? .paired(World.studio) : .failed(.digitsDiffer)))
        #expect(world.store.saved == (isSame ? [World.studio] : []))
    }

    @Test func aScannedCodeNeedsNoAnswer() async {
        let model = makeModel()
        let task = await compare(model)
        model.confirm(true)
        #expect(world.pairing.answers.isEmpty)
        model.cancel()
        world.pairing.fail(CancellationError())
        await task.value
    }
}
