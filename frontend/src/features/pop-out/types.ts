export interface PopOutActions {
  /** Close the small window and show the chat in the main window again. */
  onReturn: () => void;
  /** Bring the small window to the front. */
  onShow: () => void;
}
