import Foundation

let server = CableServer()
server.onText = { text in
    server.send(Data(("got " + text).utf8), text: true)
    server.send(Data(count: 200_000), text: false)
}
server.start()
RunLoop.main.run()
