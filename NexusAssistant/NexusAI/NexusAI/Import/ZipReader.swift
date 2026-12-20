import Foundation
import Compression

// MARK: - Errors

nonisolated enum ZipReaderError: LocalizedError {
    case invalidArchive
    case entryNotFound(String)
    case unsupportedCompression(UInt16)
    case decompressionFailed
    case corruptEntry(String)

    var errorDescription: String? {
        switch self {
        case .invalidArchive: "The file is not a valid ZIP archive."
        case let .entryNotFound(name): "ZIP entry not found: \(name)"
        case let .unsupportedCompression(m): "Unsupported compression method \(m)."
        case .decompressionFailed: "Failed to decompress a ZIP entry."
        case let .corruptEntry(name): "Corrupt ZIP entry: \(name)"
        }
    }
}

// MARK: - ZipReader

nonisolated struct ZipReader: Sendable {
    private let data: Data
    private let entries: [ZipEntry]

    private struct ZipEntry: Sendable {
        let name: String
        let compressionMethod: UInt16
        let compressedSize: UInt64
        let uncompressedSize: UInt64
        let localHeaderOffset: UInt64
        let crc32: UInt32
    }

    init(data: Data) throws {
        self.data = data
        self.entries = try Self.parseCentralDirectory(data)
    }

    func entryNames() -> [String] {
        entries.map(\.name)
    }

    func extract(_ name: String) throws -> Data {
        let normalized = Self.normalizeEntryName(name)
        guard let entry = entries.first(where: { Self.normalizeEntryName($0.name) == normalized || $0.name == name }) else {
            throw ZipReaderError.entryNotFound(name)
        }
        return try extract(entry)
    }

    // MARK: - Parse central directory

    private static func parseCentralDirectory(_ data: Data) throws -> [ZipEntry] {
        guard let eocdOffset = findEndOfCentralDirectory(in: data) else {
            throw ZipReaderError.invalidArchive
        }

        let (totalEntries, cdSize, cdOffset) = try parseEOCD(data: data, offset: eocdOffset)

        var result: [ZipEntry] = []
        result.reserveCapacity(Int(min(totalEntries, 10_000)))

        var pos = Int(cdOffset)
        let cdEnd = pos + Int(cdSize)
        guard cdEnd <= data.count else { throw ZipReaderError.invalidArchive }

        var parsed = 0
        while pos + 46 <= cdEnd, parsed < totalEntries {
            let sig = Self.readUInt32(data, pos)
            guard sig == 0x02014b50 else { break }

            let compressionMethod = Self.readUInt16(data, pos + 10)
            let crc32 = Self.readUInt32(data, pos + 16)
            var compressedSize = UInt64(Self.readUInt32(data, pos + 20))
            var uncompressedSize = UInt64(Self.readUInt32(data, pos + 24))
            let fileNameLen = Int(Self.readUInt16(data, pos + 28))
            let extraLen = Int(Self.readUInt16(data, pos + 30))
            let commentLen = Int(Self.readUInt16(data, pos + 32))
            var localHeaderOffset = UInt64(Self.readUInt32(data, pos + 42))

            let nameStart = pos + 46
            guard nameStart + fileNameLen <= data.count else { break }
            let nameData = data.subdata(in: nameStart ..< nameStart + fileNameLen)
            guard let name = String(data: nameData, encoding: .utf8) ?? String(data: nameData, encoding: .isoLatin1) else {
                pos = nameStart + fileNameLen + extraLen + commentLen
                parsed += 1
                continue
            }

            if name.hasPrefix("__MACOSX/") {
                pos = nameStart + fileNameLen + extraLen + commentLen
                parsed += 1
                continue
            }

            let extraStart = nameStart + fileNameLen
            if extraLen > 0, extraStart + extraLen <= data.count {
                let extra = data.subdata(in: extraStart ..< extraStart + extraLen)
                if compressedSize == 0xFFFF_FFFF || uncompressedSize == 0xFFFF_FFFF || localHeaderOffset == 0xFFFF_FFFF {
                    if let zip64 = parseZip64Extra(extra) {
                        if compressedSize == 0xFFFF_FFFF { compressedSize = zip64.compressedSize }
                        if uncompressedSize == 0xFFFF_FFFF { uncompressedSize = zip64.uncompressedSize }
                        if localHeaderOffset == 0xFFFF_FFFF { localHeaderOffset = zip64.localHeaderOffset }
                    }
                }
            }

            result.append(
                ZipEntry(
                    name: name,
                    compressionMethod: compressionMethod,
                    compressedSize: compressedSize,
                    uncompressedSize: uncompressedSize,
                    localHeaderOffset: localHeaderOffset,
                    crc32: crc32
                )
            )

            pos = nameStart + fileNameLen + extraLen + commentLen
            parsed += 1
        }

        return result
    }

    private struct Zip64Extra {
        let uncompressedSize: UInt64
        let compressedSize: UInt64
        let localHeaderOffset: UInt64
    }

    private static func parseZip64Extra(_ extra: Data) -> Zip64Extra? {
        var offset = 0
        var uncompressed: UInt64?
        var compressed: UInt64?
        var localOffset: UInt64?

        while offset + 4 <= extra.count {
            let headerID = Self.readUInt16(extra, offset)
            let dataSize = Int(Self.readUInt16(extra, offset + 2))
            offset += 4
            guard offset + dataSize <= extra.count else { break }

            if headerID == 0x0001 {
                var fieldOffset = offset
                let end = offset + dataSize
                if fieldOffset + 8 <= end, uncompressed == nil {
                    uncompressed = Self.readUInt64(extra, fieldOffset)
                    fieldOffset += 8
                }
                if fieldOffset + 8 <= end, compressed == nil {
                    compressed = Self.readUInt64(extra, fieldOffset)
                    fieldOffset += 8
                }
                if fieldOffset + 8 <= end, localOffset == nil {
                    localOffset = Self.readUInt64(extra, fieldOffset)
                }
            }

            offset += dataSize
        }

        guard let u = uncompressed, let c = compressed, let l = localOffset else { return nil }
        return Zip64Extra(uncompressedSize: u, compressedSize: c, localHeaderOffset: l)
    }

    private static func findEndOfCentralDirectory(in data: Data) -> Int? {
        let minEOCD = 22
        guard data.count >= minEOCD else { return nil }
        let searchStart = max(0, data.count - 65_557)
        var i = data.count - minEOCD
        while i >= searchStart {
            if Self.readUInt32(data, i) == 0x06054b50 { return i }
            i -= 1
        }
        return nil
    }

    private static func parseEOCD(data: Data, offset: Int) throws -> (totalEntries: UInt64, cdSize: UInt64, cdOffset: UInt64) {
        guard offset + 22 <= data.count else { throw ZipReaderError.invalidArchive }

        var totalEntries = UInt64(Self.readUInt16(data, offset + 10))
        var cdSize = UInt64(Self.readUInt32(data, offset + 12))
        var cdOffset = UInt64(Self.readUInt32(data, offset + 16))

        let needsZip64 = totalEntries == 0xFFFF
            || cdSize == 0xFFFF_FFFF
            || cdOffset == 0xFFFF_FFFF

        if needsZip64, let zip64 = parseZip64EndOfCentralDirectory(data: data, eocdOffset: offset) {
            totalEntries = zip64.totalEntries
            cdSize = zip64.cdSize
            cdOffset = zip64.cdOffset
        }

        return (totalEntries, cdSize, cdOffset)
    }

    private struct Zip64EOCD {
        let totalEntries: UInt64
        let cdSize: UInt64
        let cdOffset: UInt64
    }

    private static func parseZip64EndOfCentralDirectory(data: Data, eocdOffset: Int) -> Zip64EOCD? {
        guard eocdOffset >= 20 else { return nil }
        let locatorOffset = eocdOffset - 20
        guard Self.readUInt32(data, locatorOffset) == 0x07064b50 else { return nil }

        let zip64EOCDOffset = Int(Self.readUInt64(data, locatorOffset + 8))
        guard zip64EOCDOffset >= 0, zip64EOCDOffset + 56 <= data.count else { return nil }
        guard Self.readUInt32(data, zip64EOCDOffset) == 0x06064b50 else { return nil }

        let totalEntries = Self.readUInt64(data, zip64EOCDOffset + 32)
        let cdSize = Self.readUInt64(data, zip64EOCDOffset + 40)
        let cdOffset = Self.readUInt64(data, zip64EOCDOffset + 48)
        return Zip64EOCD(totalEntries: totalEntries, cdSize: cdSize, cdOffset: cdOffset)
    }

    // MARK: - Extract

    private func extract(_ entry: ZipEntry) throws -> Data {
        let localOffset = Int(entry.localHeaderOffset)
        guard localOffset + 30 <= data.count else { throw ZipReaderError.corruptEntry(entry.name) }
        guard Self.readUInt32(data, localOffset) == 0x04034b50 else {
            throw ZipReaderError.corruptEntry(entry.name)
        }

        let fileNameLen = Int(Self.readUInt16(data, localOffset + 26))
        let extraLen = Int(Self.readUInt16(data, localOffset + 28))
        let dataStart = localOffset + 30 + fileNameLen + extraLen
        let dataEnd = dataStart + Int(entry.compressedSize)
        guard dataEnd <= data.count else { throw ZipReaderError.corruptEntry(entry.name) }

        let compressedPayload = data.subdata(in: dataStart ..< dataEnd)

        switch entry.compressionMethod {
        case 0:
            return compressedPayload
        case 8:
            return try deflateRaw(compressedPayload, uncompressedSize: entry.uncompressedSize)
        default:
            throw ZipReaderError.unsupportedCompression(entry.compressionMethod)
        }
    }

    private func deflateRaw(_ input: Data, uncompressedSize: UInt64) throws -> Data {
        let expected = Int(clamping: uncompressedSize)
        var output = Data()
        output.reserveCapacity(expected > 0 ? expected : max(input.count * 4, 4096))
        guard !input.isEmpty else { return output }

        let dummyDst = UnsafeMutablePointer<UInt8>.allocate(capacity: 1)
        defer { dummyDst.deallocate() }
        var stream = compression_stream(dst_ptr: dummyDst, dst_size: 0, src_ptr: UnsafePointer(dummyDst), src_size: 0, state: nil)
        guard compression_stream_init(&stream, COMPRESSION_STREAM_DECODE, COMPRESSION_ZLIB) == COMPRESSION_STATUS_OK else {
            throw ZipReaderError.decompressionFailed
        }
        defer { compression_stream_destroy(&stream) }

        let chunkSize = 65_536
        let outBuffer = UnsafeMutablePointer<UInt8>.allocate(capacity: chunkSize)
        defer { outBuffer.deallocate() }

        // Keep the input pointer valid for the whole decode by doing all work inside withUnsafeBytes.
        try input.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
            guard let base = raw.bindMemory(to: UInt8.self).baseAddress else { throw ZipReaderError.decompressionFailed }
            stream.src_ptr = base
            stream.src_size = raw.count
            var status = COMPRESSION_STATUS_OK
            repeat {
                stream.dst_ptr = outBuffer
                stream.dst_size = chunkSize
                let flags = stream.src_size == 0 ? Int32(COMPRESSION_STREAM_FINALIZE.rawValue) : 0
                status = compression_stream_process(&stream, flags)
                let produced = chunkSize - stream.dst_size
                if produced > 0 { output.append(outBuffer, count: produced) }
                if status == COMPRESSION_STATUS_ERROR { throw ZipReaderError.decompressionFailed }
                // No progress with all input consumed: the stream is truncated.
                if produced == 0, stream.src_size == 0, status == COMPRESSION_STATUS_OK, flags != 0 { break }
            } while status != COMPRESSION_STATUS_END
        }
        return output
    }

    // MARK: - Helpers

    private static func normalizeEntryName(_ name: String) -> String {
        name.replacingOccurrences(of: "\\", with: "/")
    }

    private static func readUInt16(_ data: Data, _ offset: Int) -> UInt16 {
        UInt16(data[offset]) | (UInt16(data[offset + 1]) << 8)
    }

    private static func readUInt32(_ data: Data, _ offset: Int) -> UInt32 {
        UInt32(data[offset])
            | (UInt32(data[offset + 1]) << 8)
            | (UInt32(data[offset + 2]) << 16)
            | (UInt32(data[offset + 3]) << 24)
    }

    private static func readUInt64(_ data: Data, _ offset: Int) -> UInt64 {
        UInt64(Self.readUInt32(data, offset))
            | (UInt64(Self.readUInt32(data, offset + 4)) << 32)
    }
}