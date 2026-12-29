import Foundation
import Network

/// Waits for the Jetson to connect through the USB cable. It listens only on the phone's own
/// loopback address, so nothing on Wi-Fi or cellular can reach it. Everything runs on the main queue.
final class CableServer {
    static let PORT: UInt16 = 8766

    var onOpen: (() -> Void)?
    var onText: ((String) -> Void)?
    var onClose: (() -> Void)?

    private var listener: NWListener?
    private var link: NWConnection?
    private var wanted = false

    func start() {
        wanted = true
        listener?.stateUpdateHandler = nil
        listener?.cancel()
        let ws = NWProtocolWebSocket.Options()
        ws.autoReplyPing = true
        let p = NWParameters.tcp
        p.allowLocalEndpointReuse = true
        p.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: NWEndpoint.Port(rawValue: CableServer.PORT)!)
        p.defaultProtocolStack.applicationProtocols.insert(ws, at: 0)
        guard let l = try? NWListener(using: p) else { again(); return }
        listener = l
        l.newConnectionHandler = { [weak self] c in self?.accept(c) }
        l.stateUpdateHandler = { [weak self] state in
            if case .failed = state { self?.again() }
        }
        l.start(queue: .main)
    }

    func stop() {
        wanted = false
        listener?.stateUpdateHandler = nil
        listener?.cancel()
        listener = nil
        close()
    }

    /// Hang up. The Jetson notices and tries again by itself.
    func close() {
        guard let c = link else { return }
        link = nil
        c.stateUpdateHandler = nil
        c.cancel()
        onClose?()
    }

    private func again() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            if self?.wanted == true { self?.start() }
        }
    }

    private func accept(_ c: NWConnection) {
        close()
        link = c
        c.stateUpdateHandler = { [weak self, weak c] state in
            guard let self = self, let c = c, c === self.link else { return }
            switch state {
            case .ready:
                self.onOpen?()
                self.receive(c)
            case .failed, .cancelled: self.close()
            default: break
            }
        }
        c.start(queue: .main)
    }

    private func receive(_ c: NWConnection) {
        c.receiveMessage { [weak self] data, context, _, error in
            guard let self = self, c === self.link else { return }
            let meta = context?.protocolMetadata(definition: NWProtocolWebSocket.definition) as? NWProtocolWebSocket.Metadata
            if error != nil || meta == nil || meta?.opcode == .close { self.close(); return }
            if meta?.opcode == .text, let d = data, let text = String(data: d, encoding: .utf8) { self.onText?(text) }
            self.receive(c)
        }
    }

    func send(_ data: Data, text: Bool, done: @escaping () -> Void = {}) {
        guard let c = link else { done(); return }
        let meta = NWProtocolWebSocket.Metadata(opcode: text ? .text : .binary)
        let context = NWConnection.ContentContext(identifier: "message", metadata: [meta])
        c.send(content: data, contentContext: context, isComplete: true, completion: .contentProcessed { _ in done() })
    }
}
