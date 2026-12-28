import SkynetCore
import SkynetUI
import SwiftUI

/// Step 5: the budget limit and the start, in one view.
struct StartStepView: View {
    let state: RunSetupReviewModel.State
    let model: RunSetupReviewModel
    let onOpenRun: (String) -> Void
    @Environment(\.accessibilityVoiceOverEnabled) private var isVoiceOverOn
    @Environment(\.accessibilitySwitchControlEnabled) private var isSwitchControlOn
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    var body: some View {
        VStack(alignment: .leading, spacing: SpacingTokens.xl) {
            if let runID = state.startedRunID {
                VStack(spacing: 0) {
                    SkynetEmptyState(icon: .checkCircle, title: Localized.setup("start.done"))
                    SkynetButton(Localized.setup("start.open")) { onOpenRun(runID) }
                        .accessibilityIdentifier("setup-open-run")
                }
            } else {
                ReviewBanners(state: state, model: model)
                // An open start has its own limit, also when the review did not load again.
                if let goal = state.review?.goal { SkynetText(goal) }
                VStack(alignment: .leading, spacing: SpacingTokens.xs) {
                    SkynetText(Localized.setup("review.limit"), color: ColorTokens.text2)
                    SkynetText(
                        state.limitCents.map(Localized.money) ?? Localized.setup("review.none"),
                        style: TypeTokens.display)
                }
                .accessibilityElement(children: .combine)
                if state.busy == .start {
                    SetupLoading(text: Localized.setup("start.working"))
                } else if needsButton {
                    SkynetButton(Localized.setup("start.button"), action: start).disabled(!state.canStart)
                } else {
                    SlideToStart(action: start).disabled(!state.canStart)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// A slide is hard or impossible with these. Very large text also has no room in the track.
    private var needsButton: Bool {
        isVoiceOverOn || isSwitchControlOn || dynamicTypeSize.isAccessibilitySize
    }

    private func start() {
        Task { await model.start() }
    }
}

/// The handle goes along the reading direction. A pull that stops early goes back and starts nothing.
struct SlideToStart: View {
    let action: () -> Void
    // The system can end a touch by itself. This value then goes back without a call.
    @GestureState private var translation = 0.0
    @Environment(\.layoutDirection) private var layoutDirection
    @Environment(\.isEnabled) private var isEnabled
    @ScaledMetric(relativeTo: .body) private var handleSize = TouchTarget.minimum + SpacingTokens.md

    var body: some View {
        let isRightToLeft = layoutDirection == .rightToLeft
        GeometryReader { geometry in
            let slide = RunSetupSlide(
                trackWidth: geometry.size.width, handleWidth: handleSize, isRightToLeft: isRightToLeft)
            ZStack(alignment: .leading) {
                SkynetText(Localized.setup("start.slide"), style: TypeTokens.label, color: ColorTokens.text2)
                    .multilineTextAlignment(.center)
                    .padding(.horizontal, handleSize)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                SkynetIcon(isRightToLeft ? .caretLeft : .caretRight, weight: .bold)
                    .foregroundStyle(ColorTokens.onInkFill.color)
                    .frame(width: handleSize, height: handleSize)
                    .background(ColorTokens.inkFill.color, in: shape)
                    .contentShape(Rectangle())
                    .offset(x: slide.position(distance: slide.distance(translation: translation)))
                    .gesture(
                        DragGesture(coordinateSpace: .global)
                            .updating($translation) { value, translation, _ in translation = value.translation.width }
                            .onEnded { value in
                                let distance = slide.distance(translation: value.translation.width)
                                if isEnabled, slide.completes(distance: distance) { action() }
                            })
            }
            // The slide counts its positions from the left in every language.
            .environment(\.layoutDirection, .leftToRight)
        }
        .frame(height: handleSize)
        .background(ColorTokens.muted.color, in: shape)
        .overlay(shape.stroke(ColorTokens.border.color))
        .opacity(isEnabled ? 1 : 0.5)
        // Voice Control and a full keyboard press it as a button.
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Localized.setup("start.button"))
        .accessibilityAddTraits(.isButton)
        .accessibilityAction { if isEnabled { action() } }
        .accessibilityIdentifier("setup-slide")
    }

    private var shape: RoundedRectangle { RoundedRectangle(cornerRadius: RadiusTokens.xl) }
}
