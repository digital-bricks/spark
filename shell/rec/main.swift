// spark-rec: a meeting's two tracks on the Mac.
//
//   spark-rec --out <folder> [--mode call|room] [--no-voice-processing]
//
// Writes <folder>/mic.wav (the microphone, "us") and, in call mode, <folder>/system.wav (everything the Mac plays,
// "them", through a Core Audio process tap: macOS 14.2+, no driver). Both are mono 16-bit WAV at the device's own
// rate, written as the sound comes and their header fixed every second, so a crash loses a second, not the meeting.
// <folder>/rec.json says, per track, its rate and the host time of its first sample, so the engine lines them up.
//
// On stdout, one JSON line a second: {"t": seconds, "mic": dBFS, "system": dBFS} (null when a track has had no
// sound at all yet). It stops when stdin closes (the engine closes it, as the shell stops the engine) or on
// SIGINT/SIGTERM, and prints {"stopped": true, …} last. Errors: {"error": "…"} on stdout and exit 1.
//
// Permissions: the microphone, and "System Audio Recording Only" (Privacy & Security → Screen & System Audio
// Recording), asked of the app that started this (Spark.app, whose Info.plist carries NSMicrophoneUsageDescription
// and NSAudioCaptureUsageDescription). Without the second, macOS gives the tap silence rather than an error: the
// window's meter is how the user finds out.

import AVFoundation
import CoreAudio
import Foundation

// MARK: - output

let out = FileHandle.standardOutput
let outLock = NSLock()
func say(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys]) else { return }
    outLock.lock()
    out.write(data)
    out.write("\n".data(using: .utf8)!)
    outLock.unlock()
}
func fail(_ message: String) -> Never {
    say(["error": message])
    exit(1)
}

// MARK: - a WAV written as it comes

final class Track {
    let name: String
    let url: URL
    var rate: Double = 0
    var firstHostTime: UInt64 = 0
    var samples: Int64 = 0
    private var handle: FileHandle?
    private var sinceFix: Int64 = 0
    // the level over the last second, for the meter
    private var sumSquares: Double = 0
    private var count: Int = 0
    private(set) var everHeard = false
    private let queue: DispatchQueue

    init(name: String, folder: URL) {
        self.name = name
        self.url = folder.appendingPathComponent("\(name).wav")
        self.queue = DispatchQueue(label: "spark-rec.\(name)")
    }

    func open(rate: Double) {
        queue.sync {
            self.rate = rate
            FileManager.default.createFile(atPath: url.path, contents: header(dataBytes: 0))
            handle = try? FileHandle(forWritingTo: url)
            handle?.seekToEndOfFile()
        }
    }

    /// Mono float samples (−1…1) from an audio thread: copied, then written on this track's own queue.
    func append(_ mono: [Float], hostTime: UInt64) {
        queue.async { [self] in
            guard let handle else { return }
            if samples == 0 { firstHostTime = hostTime }
            var pcm = [Int16](repeating: 0, count: mono.count)
            for (i, x) in mono.enumerated() {
                let c = max(-1, min(1, x))
                pcm[i] = Int16(c * 32767)
                sumSquares += Double(c * c)
                if c != 0 { everHeard = true }
            }
            count += mono.count
            pcm.withUnsafeBufferPointer { handle.write(Data(buffer: $0)) }
            samples += Int64(mono.count)
            sinceFix += Int64(mono.count)
            if Double(sinceFix) >= rate { fixHeader(); sinceFix = 0 }
        }
    }

    /// dBFS over what came since the last call; nil while nothing but silence has ever come.
    func level() -> Double? {
        queue.sync {
            defer { sumSquares = 0; count = 0 }
            guard everHeard, count > 0 else { return nil }
            let rms = (sumSquares / Double(count)).squareRoot()
            return rms > 0 ? (20 * log10(rms) * 10).rounded() / 10 : -120
        }
    }

    func close() {
        queue.sync {
            fixHeader()
            try? handle?.close()
            handle = nil
        }
    }

    var seconds: Double { rate > 0 ? Double(samples) / rate : 0 }

    private func fixHeader() {
        guard let handle else { return }
        let end = handle.offsetInFile
        handle.seek(toFileOffset: 0)
        handle.write(header(dataBytes: UInt32(clamping: samples * 2)))
        handle.seek(toFileOffset: end)
        try? handle.synchronize()
    }

    private func header(dataBytes: UInt32) -> Data {
        var d = Data()
        func u32(_ v: UInt32) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        func u16(_ v: UInt16) { withUnsafeBytes(of: v.littleEndian) { d.append(contentsOf: $0) } }
        let r = UInt32(rate.rounded())
        d.append("RIFF".data(using: .ascii)!); u32(36 + dataBytes)
        d.append("WAVE".data(using: .ascii)!)
        d.append("fmt ".data(using: .ascii)!); u32(16); u16(1); u16(1); u32(r); u32(r * 2); u16(2); u16(16)
        d.append("data".data(using: .ascii)!); u32(dataBytes)
        return d
    }
}

// MARK: - arguments

var folder: URL?
var mode = "call"
var voiceProcessing: Bool? = nil  // default: on for a call (echo cancellation), off in the room (it would treat a
                                  // phone on speakerphone as noise to remove)
var argv = CommandLine.arguments.dropFirst().makeIterator()
while let a = argv.next() {
    switch a {
    case "--out": folder = argv.next().map { URL(fileURLWithPath: $0) }
    case "--mode": mode = argv.next() ?? "call"
    case "--no-voice-processing": voiceProcessing = false
    case "--voice-processing": voiceProcessing = true
    default: fail("unknown argument \(a)")
    }
}
guard let folder else { fail("--out <folder> is required") }
guard mode == "call" || mode == "room" else { fail("--mode is call or room") }
try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)

var voiceProcessingOn = voiceProcessing ?? (mode == "call")
let mic = Track(name: "mic", folder: folder)
let system: Track? = mode == "call" ? Track(name: "system", folder: folder) : nil

// MARK: - the microphone

let engine = AVAudioEngine()
let input = engine.inputNode
if voiceProcessingOn {
    // Echo cancellation against what the Mac plays: without headphones, the mic hears the other side too.
    do { try input.setVoiceProcessingEnabled(true) } catch { voiceProcessingOn = false }
    if voiceProcessingOn, #available(macOS 14.0, *) {
        // Don't turn the call itself down while we record.
        input.voiceProcessingOtherAudioDuckingConfiguration =
            AVAudioVoiceProcessingOtherAudioDuckingConfiguration(enableAdvancedDucking: false, duckingLevel: .min)
    }
}
let micFormat = input.outputFormat(forBus: 0)
guard micFormat.sampleRate > 0, micFormat.channelCount > 0 else { fail("no microphone") }
mic.open(rate: micFormat.sampleRate)
input.installTap(onBus: 0, bufferSize: 4800, format: micFormat) { buffer, when in
    guard let ch = buffer.floatChannelData else { return }
    let n = Int(buffer.frameLength)
    // channel 0 only: voice processing hands back several channels, the first is the processed voice
    let mono = Array(UnsafeBufferPointer(start: ch[0], count: n))
    mic.append(mono, hostTime: when.isHostTimeValid ? when.hostTime : mach_absolute_time())
}

// MARK: - the system audio, through a process tap

let debug = ProcessInfo.processInfo.environment["SPARK_REC_DEBUG"] != nil
var debugCount = 0
var tapID = AudioObjectID(kAudioObjectUnknown)
var aggregateID = AudioObjectID(kAudioObjectUnknown)
var ioProc: AudioDeviceIOProcID?

func property<T>(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector, _ initial: T) -> T? {
    var address = AudioObjectPropertyAddress(mSelector: selector, mScope: kAudioObjectPropertyScopeGlobal,
                                             mElement: kAudioObjectPropertyElementMain)
    var value = initial
    var size = UInt32(MemoryLayout<T>.size)
    let status = withUnsafeMutablePointer(to: &value) { AudioObjectGetPropertyData(object, &address, 0, nil, &size, $0) }
    return status == noErr ? value : nil
}

func startTap(_ track: Track) {
    guard #available(macOS 14.2, *) else { fail("system audio needs macOS 14.2 or later") }
    let description = CATapDescription(stereoGlobalTapButExcludeProcesses: [])
    description.uuid = UUID()
    description.name = "Spark meeting"
    description.isPrivate = true
    description.muteBehavior = .unmuted
    var status = AudioHardwareCreateProcessTap(description, &tapID)
    guard status == noErr else { fail("could not tap the system audio (\(status))") }

    guard let format = property(tapID, kAudioTapPropertyFormat, AudioStreamBasicDescription()) else {
        fail("could not read the tap's format")
    }
    guard let outputID = property(AudioObjectID(kAudioObjectSystemObject), kAudioHardwarePropertyDefaultSystemOutputDevice,
                                  AudioObjectID(kAudioObjectUnknown)),
          let outputUID = property(outputID, kAudioDevicePropertyDeviceUID, "" as CFString) else {
        fail("no output device")
    }
    let aggregate: [String: Any] = [
        kAudioAggregateDeviceNameKey: "Spark meeting",
        kAudioAggregateDeviceUIDKey: UUID().uuidString,
        kAudioAggregateDeviceMainSubDeviceKey: outputUID as String,
        kAudioAggregateDeviceIsPrivateKey: true,
        kAudioAggregateDeviceIsStackedKey: false,
        kAudioAggregateDeviceTapAutoStartKey: true,
        kAudioAggregateDeviceSubDeviceListKey: [[kAudioSubDeviceUIDKey: outputUID as String]],
        kAudioAggregateDeviceTapListKey: [[kAudioSubTapDriftCompensationKey: true,
                                           kAudioSubTapUIDKey: description.uuid.uuidString]],
    ]
    status = AudioHardwareCreateAggregateDevice(aggregate as CFDictionary, &aggregateID)
    guard status == noErr else { fail("could not make the aggregate device (\(status))") }

    track.open(rate: format.mSampleRate)
    let channels = Int(format.mChannelsPerFrame)
    let interleaved = format.mFormatFlags & kAudioFormatFlagIsNonInterleaved == 0
    let isFloat = format.mFormatFlags & kAudioFormatFlagIsFloat != 0
    guard isFloat, format.mBitsPerChannel == 32 else { fail("unexpected tap format (\(format.mFormatFlags))") }

    status = AudioDeviceCreateIOProcIDWithBlock(&ioProc, aggregateID, DispatchQueue(label: "spark-rec.tap")) {
        _, inputData, inputTime, _, _ in
        let list = UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating: inputData))
        guard list.count > 0 else { return }
        if debug, debugCount < 3 {
            debugCount += 1
            let peaks = list.map { b -> Float in
                guard let p = b.mData?.assumingMemoryBound(to: Float.self) else { return -1 }
                return (0..<Int(b.mDataByteSize) / 4).reduce(Float(0)) { max($0, abs(p[$1])) }
            }
            say(["debug": "tap", "buffers": list.count, "channels": list.map { Int($0.mNumberChannels) },
                 "bytes": list.map { Int($0.mDataByteSize) }, "peaks": peaks])
        }
        var mono: [Float] = []
        if interleaved || list.count == 1 {
            let b = list[0]
            guard let p = b.mData?.assumingMemoryBound(to: Float.self) else { return }
            let ch = interleaved ? max(Int(b.mNumberChannels), 1) : 1
            let frames = Int(b.mDataByteSize) / 4 / ch
            mono = [Float](repeating: 0, count: frames)
            for f in 0..<frames {
                var s: Float = 0
                for c in 0..<ch { s += p[f * ch + c] }
                mono[f] = s / Float(ch)
            }
        } else {
            let frames = Int(list[0].mDataByteSize) / 4
            mono = [Float](repeating: 0, count: frames)
            let used = min(list.count, max(channels, 1))
            for k in 0..<used {
                guard let p = list[k].mData?.assumingMemoryBound(to: Float.self) else { continue }
                for f in 0..<frames { mono[f] += p[f] / Float(used) }
            }
        }
        track.append(mono, hostTime: inputTime.pointee.mHostTime)
    }
    guard status == noErr, let ioProc else { fail("could not read the aggregate device (\(status))") }
    status = AudioDeviceStart(aggregateID, ioProc)
    guard status == noErr else { fail("could not start the system audio (\(status))") }
}

func stopTap() {
    if let ioProc, aggregateID != kAudioObjectUnknown {
        AudioDeviceStop(aggregateID, ioProc)
        AudioDeviceDestroyIOProcID(aggregateID, ioProc)
    }
    if aggregateID != kAudioObjectUnknown { AudioHardwareDestroyAggregateDevice(aggregateID) }
    if tapID != kAudioObjectUnknown, #available(macOS 14.2, *) { AudioHardwareDestroyProcessTap(tapID) }
}

// MARK: - run

if let system { startTap(system) }
do { try engine.start() } catch { stopTap(); fail("could not start the microphone (\(error.localizedDescription))") }

var timebase = mach_timebase_info_data_t()
mach_timebase_info(&timebase)
func hostSeconds(_ t: UInt64) -> Double { Double(t) * Double(timebase.numer) / Double(timebase.denom) / 1e9 }

let started = Date()
say(["started": true, "mode": mode, "voice_processing": voiceProcessingOn, "mic_rate": mic.rate,
     "system_rate": system?.rate ?? NSNull()])

var stopping = false
let stopLock = NSLock()
func stop() {
    stopLock.lock()
    defer { stopLock.unlock() }
    if stopping { return }
    stopping = true
    engine.stop()
    input.removeTap(onBus: 0)
    stopTap()
    mic.close()
    system?.close()
    var tracks: [String: Any] = [:]
    for t in [mic, system].compactMap({ $0 }) {
        tracks[t.name] = ["file": "\(t.name).wav", "rate": t.rate, "samples": t.samples, "seconds": t.seconds,
                          "first_host_time": hostSeconds(t.firstHostTime), "heard": t.everHeard]
    }
    let info: [String: Any] = ["format": "spark-rec/1", "mode": mode, "voice_processing": voiceProcessingOn,
                               "started": ISO8601DateFormatter().string(from: started), "tracks": tracks]
    if let data = try? JSONSerialization.data(withJSONObject: info, options: [.prettyPrinted, .sortedKeys]) {
        try? data.write(to: folder.appendingPathComponent("rec.json"))
    }
    say(["stopped": true, "seconds": mic.seconds, "system_heard": system?.everHeard ?? NSNull()])
    exit(0)
}

var signalSources: [DispatchSourceSignal] = []
for sig in [SIGINT, SIGTERM] {
    signal(sig, SIG_IGN)
    let source = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    source.setEventHandler { stop() }
    source.resume()
    signalSources.append(source)
}

// stdin closing is the engine saying stop
Thread.detachNewThread {
    var byte: UInt8 = 0
    while read(0, &byte, 1) > 0 {}  // blocks until the engine closes the pipe (or the process that started us ends)
    DispatchQueue.main.async { stop() }
}

let meter = DispatchSource.makeTimerSource(queue: .main)
meter.schedule(deadline: .now() + 1, repeating: 1)
meter.setEventHandler {
    say(["t": (Date().timeIntervalSince(started) * 10).rounded() / 10,
         "mic": mic.level() ?? NSNull(), "system": system.map { $0.level() ?? NSNull() } ?? NSNull()])
}
meter.resume()

dispatchMain()
