// quack-audio: microphone and speaker with macOS echo cancellation (voice processing).
//
// The mic hears Claude's own spoken reply almost as loud as you. Volume rules cannot tell the two apart,
// so the listener kept interrupting itself. macOS voice processing (the FaceTime echo canceller) removes
// what the Mac plays from what the mic hears, but only for sound played through the same audio unit.
// So this helper does both sides:
//
//   stdout   the mic, echo removed: 16 kHz mono 16-bit little-endian PCM, without end
//   SOCK     the speaker: one line per connection
//              "play <path to wav>"  play it; answers "done" when it has finished or was stopped
//              "stop"                stop what is playing; answers "ok"
//
// The Kokoro speaker plays through SOCK while it exists and falls back to afplay otherwise.
// Build: swiftc -O -o build/quack-audio audio/main.swift (bin/quack does it when needed).

import AVFoundation
import Foundation

let sockPath = NSHomeDirectory() + "/.cache/quack/audio.sock"

func fail(_ msg: String) -> Never {
    FileHandle.standardError.write(("quack-audio: " + msg + "\n").data(using: .utf8)!)
    unlink(sockPath)
    exit(2)
}

let engine = AVAudioEngine()
let input = engine.inputNode
// Touch the output side before voice processing is switched on, or the output unit fails to
// initialise (-10875) when the engine starts.
let output = engine.outputNode
let mixer = engine.mainMixerNode
do {
    try input.setVoiceProcessingEnabled(true)
} catch {
    fail("voice processing could not be enabled: \(error)")
}
if #available(macOS 14.0, *) {
    // Voice processing ducks other apps' sound by default (Apple Music); keep that to a minimum.
    input.voiceProcessingOtherAudioDuckingConfiguration =
        AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
}

// Speaker side: Kokoro writes 24 kHz mono wav files
let player = AVAudioPlayerNode()
engine.attach(player)
let playFormat = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
engine.connect(player, to: mixer, format: playFormat)
engine.connect(mixer, to: output, format: output.inputFormat(forBus: 0))

// Mic side: convert whatever voice processing gives to 16 kHz mono Int16 for webrtcvad and Whisper
let inFormat = input.outputFormat(forBus: 0)
let outFormat = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true)!
// Voice processing hands over several channels (10 on a Studio Display), all the same processed signal.
// AVAudioConverter's downmix of those gave silence, so take channel 0 and convert only that.
let monoFormat = AVAudioFormat(standardFormatWithSampleRate: inFormat.sampleRate, channels: 1)!
guard let converter = AVAudioConverter(from: monoFormat, to: outFormat) else {
    fail("no converter from \(monoFormat) to 16 kHz mono")
}
let out = FileHandle.standardOutput
let debug = ProcessInfo.processInfo.environment["QUACK_AUDIO_DEBUG"] != nil
if debug { FileHandle.standardError.write("input format \(inFormat)\n".data(using: .utf8)!) }

input.installTap(onBus: 0, bufferSize: 1024, format: inFormat) { buf, _ in
    guard let src = buf.floatChannelData,
          let mono = AVAudioPCMBuffer(pcmFormat: monoFormat, frameCapacity: buf.frameLength) else { return }
    mono.frameLength = buf.frameLength
    mono.floatChannelData![0].update(from: src[0], count: Int(buf.frameLength))
    let cap = AVAudioFrameCount(Double(buf.frameLength) * 16000 / inFormat.sampleRate) + 64
    guard let conv = AVAudioPCMBuffer(pcmFormat: outFormat, frameCapacity: cap) else { return }
    var fed = false
    var err: NSError?
    converter.convert(to: conv, error: &err) { _, status in
        if fed {
            status.pointee = .noDataNow
            return nil
        }
        fed = true
        status.pointee = .haveData
        return mono
    }
    let n = Int(conv.frameLength)
    if n > 0, let ch = conv.int16ChannelData {
        out.write(Data(bytes: ch[0], count: n * 2))
    }
    if debug {
        var peak: Float = 0
        for i in 0..<Int(buf.frameLength) { peak = max(peak, abs(src[0][i])) }
        FileHandle.standardError.write(String(format: "peak %.4f, %d samples out\n", peak, n).data(using: .utf8)!)
    }
}

engine.prepare()
do {
    try engine.start()
} catch {
    fail("audio engine did not start: \(error)")
}
player.play()

// Socket for playback
let playLock = NSLock()

func handle(_ fd: Int32) {
    defer { close(fd) }
    var bytes = [UInt8](repeating: 0, count: 4096)
    let n = read(fd, &bytes, bytes.count)
    guard n > 0, let line = String(bytes: bytes[0..<n], encoding: .utf8)?
        .trimmingCharacters(in: .whitespacesAndNewlines) else { return }
    func reply(_ s: String) { _ = s.withCString { write(fd, $0, strlen($0)) } }

    if line == "stop" {
        player.stop()  // runs the completion of what was playing, so its "play" answers "done"
        player.play()
        reply("ok\n")
    } else if line.hasPrefix("play ") {
        let path = String(line.dropFirst(5))
        guard let file = try? AVAudioFile(forReading: URL(fileURLWithPath: path)) else {
            reply("error cannot read \(path)\n")
            return
        }
        let finished = DispatchSemaphore(value: 0)
        playLock.lock()
        if file.processingFormat.sampleRate == playFormat.sampleRate && file.processingFormat.channelCount == 1 {
            player.scheduleFile(file, at: nil, completionCallbackType: .dataPlayedBack) { _ in finished.signal() }
        } else {
            playLock.unlock()
            reply("error need 24 kHz mono, got \(file.processingFormat)\n")
            return
        }
        playLock.unlock()
        if !player.isPlaying { player.play() }
        finished.wait()
        reply("done\n")
    } else {
        reply("error unknown command\n")
    }
}

unlink(sockPath)
let srv = socket(AF_UNIX, SOCK_STREAM, 0)
var addr = sockaddr_un()
addr.sun_family = sa_family_t(AF_UNIX)
_ = withUnsafeMutablePointer(to: &addr.sun_path) { p in
    sockPath.withCString { strncpy(UnsafeMutableRawPointer(p).assumingMemoryBound(to: CChar.self), $0, 103) }
}
let bound = withUnsafePointer(to: &addr) {
    $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(srv, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) }
}
if bound != 0 { fail("cannot bind \(sockPath)") }
chmod(sockPath, 0o600)
listen(srv, 8)

// Clean up the socket on exit; the listener ending closes our stdout, and the next write raises SIGPIPE.
for sig in [SIGTERM, SIGINT, SIGHUP, SIGPIPE] {
    signal(sig) { _ in
        unlink(sockPath)
        exit(0)
    }
}

// After sleep, a long idle or a change of audio device, macOS reconfigures the engine and the mic tap
// goes silent for good. Quit; the listener notices and starts a fresh helper.
NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { _ in
    FileHandle.standardError.write("quack-audio: audio configuration changed, stopping\n".data(using: .utf8)!)
    unlink(sockPath)
    exit(3)
}

FileHandle.standardError.write("quack-audio: echo cancellation on\n".data(using: .utf8)!)
while true {
    let fd = accept(srv, nil, nil)
    if fd < 0 { continue }
    Thread.detachNewThread { handle(fd) }
}
