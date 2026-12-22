import Foundation
import Security

/// Where the app keeps the server address and login cookie. A shared keychain group
/// (first in both entitlements files, so it is the default group) lets the widget read it.
/// The password itself is never stored.
enum Vault {
    struct Login: Codable, Equatable {
        var server: URL
        var cookie: String
        var user: String
        var savedAt: Date
    }

    static var login: Login? {
        get { read("login").flatMap { try? JSONDecoder().decode(Login.self, from: $0) } }
        set { write("login", newValue.flatMap { try? JSONEncoder().encode($0) }) }
    }

    /// Last alerts the widget showed, for when the server can't be reached.
    static var alertsCache: Data? {
        get { read("alerts") }
        set { write("alerts", newValue) }
    }

    private static func query(_ key: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: "infinity",
         kSecAttrAccount as String: key]
    }

    private static func read(_ key: String) -> Data? {
        var q = query(key)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess else { return nil }
        return out as? Data
    }

    private static func write(_ key: String, _ data: Data?) {
        SecItemDelete(query(key) as CFDictionary)
        guard let data else { return }
        var q = query(key)
        q[kSecValueData as String] = data
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(q as CFDictionary, nil)
    }
}
