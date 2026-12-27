/// Decides which icons turn around in a right-to-left language.
public enum IconDirection {
    private static let directional: Set<String> = ["arrow", "caret", "sign", "paper"]
    private static let sides: Set<String> = ["left", "right", "in", "out"]

    /// Whether a Phosphor icon points along the reading direction, so it must be mirrored.
    ///
    /// - Parameter name: The Phosphor name, such as `caret-right`.
    public static func mirrors(_ name: String) -> Bool {
        let words = name.split(separator: "-").map(String.init)
        guard let first = words.first, directional.contains(first) else { return false }
        return words.contains(where: sides.contains) || words == ["paper", "plane"]
    }
}
