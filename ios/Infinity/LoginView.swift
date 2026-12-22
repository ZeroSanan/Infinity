import SwiftUI

struct LoginView: View {
    @EnvironmentObject private var session: SessionModel
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @AppStorage("server") private var server = "trade.1link.so"
    @State private var user = ""
    @State private var password = ""
    @State private var busy = false
    @State private var error: String?
    @State private var start = Date()
    @FocusState private var focus: Field?
    private enum Field { case server, user, password }

    var body: some View {
        ScrollView {
            VStack(spacing: 0) {
                mark.frame(maxWidth: 250).padding(.top, 56).padding(.bottom, 22)
                Text("Infinity").font(.largeTitle.bold())
                Text("Sign in to your dashboard").foregroundStyle(Ink.dim).padding(.top, 2).padding(.bottom, 30)

                if let text = error ?? session.notice {
                    Text(text).font(.subheadline).foregroundStyle(Ink.down)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.bottom, 14)
                }
                VStack(spacing: 12) {
                    TextField("Server address", text: $server)
                        .textContentType(.URL).keyboardType(.URL).focused($focus, equals: .server)
                        .onSubmit { focus = .user }.modifier(FieldStyle())
                    TextField("Username", text: $user)
                        .textContentType(.username).focused($focus, equals: .user)
                        .onSubmit { focus = .password }.modifier(FieldStyle())
                    SecureField("Password", text: $password)
                        .textContentType(.password).focused($focus, equals: .password)
                        .onSubmit(submit).modifier(FieldStyle())
                }
                .textInputAutocapitalization(.never).autocorrectionDisabled()

                Button(action: submit) {
                    Text(busy ? "Signing in…" : "Sign in").font(.headline)
                        .frame(maxWidth: .infinity).padding(.vertical, 15)
                        .background(.white, in: RoundedRectangle(cornerRadius: 14)).foregroundStyle(Ink.bg)
                }
                .buttonStyle(.plain).disabled(!ready).opacity(ready ? 1 : 0.45).padding(.top, 20)
            }
            .frame(maxWidth: 380).padding(.horizontal, 28).padding(.bottom, 40)
            .frame(maxWidth: .infinity)
        }
        .scrollDismissesKeyboard(.interactively)
        .background(Ink.bg.ignoresSafeArea())
    }

    private var ready: Bool { !busy && !server.isEmpty && !user.isEmpty && !password.isEmpty }

    /// The band draws itself once, then stays still.
    private var mark: some View {
        TimelineView(.animation(paused: reduceMotion || Date().timeIntervalSince(start) > 2)) { tl in
            let p = reduceMotion ? 1 : min(1, tl.date.timeIntervalSince(start) / 1.3)
            let eased = 1 - pow(1 - p, 3)
            ParadoxMark(progress: eased > 0.999 ? 1 : eased, details: eased > 0.9)
        }
    }

    private func submit() {
        guard ready else { return }
        busy = true
        error = nil
        focus = nil
        Task {
            do { try await session.signIn(server: server, user: user.trimmingCharacters(in: .whitespaces), password: password) }
            catch { self.error = error.localizedDescription }
            password = ""
            busy = false
        }
    }
}

private struct FieldStyle: ViewModifier {
    func body(content: Content) -> some View {
        content.padding(14)
            .background(Ink.panel, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(Ink.line))
    }
}
