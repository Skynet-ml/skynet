/**
 * Field heights: 44px touch targets on phones and on any device with a touch
 * pointer (the min-height rule in globals.css), the desktop height elsewhere. A fixed
 * height (not min-h) keeps fields in the same row aligned.
 */

/** Default fields: 36px on desktop. */
export const TOUCH_FIELD = "h-[44px] sm:h-9 any-pointer-coarse:h-[44px]";

/** Dense tables, toolbars and inline editors: 32px on desktop. */
export const TOUCH_FIELD_SM = "h-[44px] sm:h-8 any-pointer-coarse:h-[44px]";
