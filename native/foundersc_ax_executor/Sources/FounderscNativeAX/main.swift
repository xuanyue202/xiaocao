import AppKit
import ApplicationServices
import Foundation
import Vision

private let schemaVersion = 2
private let helperVersion = 17
private let bundleIdentifier = "com.fzzq.Mac2020"
private let maximumDepth = 12
private let maximumNodes = 1_000
private let messagingTimeoutSeconds: Float = 0.20

private let markerNeedles: [(String, String)] = [
    ("普通交易", "ordinary_trade"),
    ("登录方式", "client_login_method"),
    ("交易密码", "trade_password_label"),
    ("验 证 码", "captcha"),
    ("登 录", "client_login_submit"),
    ("买入下单", "buy_submit"),
    ("卖出下单", "sell_submit"),
    ("证券代码", "security_code"),
    ("买入价格", "buy_price"),
    ("卖出价格", "sell_price"),
    ("买入数量", "buy_quantity"),
    ("卖出数量", "sell_quantity"),
    ("当日委托", "today_orders"),
    ("当日成交", "today_trades"),
    ("持仓", "positions"),
    ("撤单", "cancel"),
    ("交易确认", "order_confirmation"),
    ("委托确认", "order_confirmation"),
    ("确认委托", "order_confirmation")
]

private struct Bounds: Codable {
    let x: Double
    let y: Double
    let width: Double
    let height: Double
}

private struct TableShape: Codable {
    let bounds: Bounds?
    let rowCount: Int
    let columnCount: Int
    let cellCount: Int?
    let readableValueCount: Int?
    let auditComplete: Bool
    let columns: [TableColumn]?
    let rowBounds: [Bounds]?
    let tableAttributeNames: [String]?
    let rowAttributeNames: [String]?
}

private struct TableColumn: Codable {
    let title: String
    let bounds: Bounds?
}

private struct Capabilities: Codable {
    let probe: Bool
    let focusUnlock: Bool
    let keychainUnlockCandidate: Bool
    let focusClientLoginCaptcha: Bool
    let keychainClientLoginFillCandidate: Bool
    let prepare: Bool
    let submit: Bool
    let cancel: Bool
    let readPositionValues: Bool
    let unattendedRecoveryProven: Bool
}

private struct ActionResult: Codable {
    let attempted: Bool
    let succeeded: Bool
    let requiresUserInput: Bool
    let confirmPressed: Bool
    let confirmationMode: String
    let unlockPathProven: Bool
}

private struct OrderReadback: Codable {
    let code: String
    let side: String
    let price: String
    let quantity: Int?
    let fieldMappingProven: Bool
    let submitControlCount: Int
    let submitted: Bool
    let saved: Bool
    let started: Bool
    let formCleared: Bool?
    var clearEvidence: [[String: String]]? = nil
    let clickMode: String
    let observedAt: String
}

private struct QueryReadback: Codable {
    let kind: String
    let captureProven: Bool
    let navigationLabelCount: Int
    let navigationClickMode: String
    let headers: [String]
    let rows: [[String: String]]
    let summaryValues: [String: String]
    let rowCount: Int
    let parsingProven: Bool
    let emptyStateProven: Bool
    let criticalConfidenceFloor: Float
    let criticalConfidenceProven: Bool
    let minimumCriticalConfidenceObserved: Float?
    let lowConfidenceCriticalHeaders: [String]
    let ocrLineCount: Int
    let observedAt: String
    var criticalCellConfidences: [[String: Float]]? = nil
    var structuralParsingProven: Bool? = nil
    var historyScope: HistoryScope? = nil
}

private struct HistoryScope: Codable {
    let schemaVersion: String = "native-history-scope.v1"
    let kind: String
    let startDate: String
    let endDate: String
    let dateControlsProven: Bool
    let allPagesCaptured: Bool
    let totalRowCount: Int
    let observedAt: String
}

private struct CancelReadback: Codable {
    let orderId: String
    let code: String
    let side: String
    let price: String
    let quantity: Int
    let orderStatus: String
    let targetMatchCount: Int
    let selectionProven: Bool
    let selectionProofMode: String
    let cancelControlCount: Int
    let cancelClicked: Bool
    let confirmationPressed: Bool
    let confirmationMode: String
    let observedAt: String
}

private struct BrokerResultReadback: Codable {
    let kind: String
    let status: String
    let brokerOrderId: String
    let messageMatched: Bool
    let acknowledgmentPressed: Bool
    let acknowledgmentMode: String
    let observedAt: String
}

// Structural metadata only: never secure-field contents, account text or titles.
private struct UnlockSnapshot: Codable {
    let phase: String
    let elapsedMs: Double
    let surfaceState: String
    let appActive: Bool
    let windowCount: Int
    let windowBounds: Bounds?
    let secureFieldBounds: Bounds?
    let secureFieldFocused: Bool
    let accountBound: Bool
}

private struct UnlockEvidence: Codable {
    let attemptId: String
    var stage: String = "preflight"
    var focusPolls: Int = 0
    var readinessPolls: Int = 0
    var totalMs: Double = 0
    var snapshots: [UnlockSnapshot] = []
}

private struct Receipt: Codable {
    var schemaVersion: Int
    var helperVersion: Int
    var command: String
    var status: String
    var reason: String
    var appRunning: Bool
    var appActive: Bool
    var appHidden: Bool
    var screenLocked: Bool
    var accessibilityTrusted: Bool
    var windowCount: Int
    var mainWindowAvailable: Bool
    var focusedWindowAvailable: Bool
    var windowReadError: Int32
    var windowBounds: Bounds?
    var surfaceState: String
    var side: String
    var nodeCount: Int
    var roleCounts: [String: Int]
    var markers: [String]
    var secureFieldCount: Int
    var confirmButtonCount: Int
    var guardedConfirmAvailable: Bool
    var unlockFailureCategory: String?
    var unlockRemainingAttempts: Int?
    var secureFieldClearedBeforeSet: Bool?
    var settableTextFieldCount: Int
    var tableShapes: [TableShape]
    var tradeAccountFingerprint: String
    var tradeAccountFingerprintCount: Int
    var capabilities: Capabilities
    var action: ActionResult?
    var orderReadback: OrderReadback?
    var queryReadback: QueryReadback?
    var cancelReadback: CancelReadback?
    var resultReadback: BrokerResultReadback?
    var timingMs: Double
    var loginNoticeDismissed: Bool? = nil
    var clientLoginNoticeDismissed: Bool? = nil
    var staleAuthErrorDismissed: Bool? = nil
    var unlockSurface: UnlockSnapshot? = nil
    var unlockEvidence: UnlockEvidence? = nil
    var secondaryClientLoginDiagnostic: [String]? = nil
    var sessionResetEvidence: SessionResetEvidence? = nil
}

private struct SessionResetEvidence: Codable {
    let processID: Int32
    var preconditionProven = false
    var alertAcknowledgmentRequested = false
    var alertAcknowledged = false
    var terminationRequested = false
    var terminationAccepted: Bool? = nil
    var processExitProven = false
}

private struct OrderFields {
    let code: AXUIElement
    let price: AXUIElement
    let quantity: AXUIElement
}

private struct Observation {
    var receipt: Receipt
    let runningApplication: NSRunningApplication?
    let applicationElement: AXUIElement?
    let primaryWindow: AXUIElement?
    let secureFields: [AXUIElement]
    let clientLoginCaptchaFields: [AXUIElement]
    let confirmButtons: [AXUIElement]
    let orderFields: OrderFields?
    let submitControls: [AXUIElement]
}

private struct TransactionDialogControls {
    let markerPresent: Bool
    let confirmButtons: [AXUIElement]
    let cancelButtons: [AXUIElement]
    let renderedText: String
}

private struct BrokerResultDialogControls {
    let kind: String
    let brokerOrderId: String
    let messageMatched: Bool
    let confirmButtons: [AXUIElement]
}

private func milliseconds(since start: DispatchTime) -> Double {
    let nanos = DispatchTime.now().uptimeNanoseconds - start.uptimeNanoseconds
    return (Double(nanos) / 1_000_000.0 * 10).rounded() / 10
}

private func attribute(_ element: AXUIElement, _ name: String) -> AnyObject? {
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else {
        return nil
    }
    return value
}

private func stringAttribute(_ element: AXUIElement, _ name: String) -> String {
    return attribute(element, name) as? String ?? ""
}

private func elementAttribute(_ element: AXUIElement, _ name: String) -> AXUIElement? {
    guard let raw = attribute(element, name),
          CFGetTypeID(raw) == AXUIElementGetTypeID() else {
        return nil
    }
    return unsafeBitCast(raw, to: AXUIElement.self)
}

private func bounds(of element: AXUIElement) -> Bounds? {
    guard let rawPosition = attribute(element, kAXPositionAttribute),
          CFGetTypeID(rawPosition) == AXValueGetTypeID(),
          let rawSize = attribute(element, kAXSizeAttribute),
          CFGetTypeID(rawSize) == AXValueGetTypeID() else {
        return nil
    }
    var point = CGPoint.zero
    var size = CGSize.zero
    guard AXValueGetValue(unsafeBitCast(rawPosition, to: AXValue.self), .cgPoint, &point),
          AXValueGetValue(unsafeBitCast(rawSize, to: AXValue.self), .cgSize, &size) else {
        return nil
    }
    return Bounds(
        x: Double(point.x),
        y: Double(point.y),
        width: Double(size.width),
        height: Double(size.height)
    )
}

private func isSettable(_ element: AXUIElement, _ name: String) -> Bool {
    var settable = DarwinBoolean(false)
    guard AXUIElementIsAttributeSettable(element, name as CFString, &settable) == .success else {
        return false
    }
    return settable.boolValue
}

private func maskedFingerprint(in value: String) -> String {
    guard let regex = try? NSRegularExpression(pattern: #"\d{8,20}"#) else {
        return ""
    }
    let range = NSRange(value.startIndex..<value.endIndex, in: value)
    guard let match = regex.firstMatch(in: value, range: range),
          let swiftRange = Range(match.range, in: value) else {
        return ""
    }
    let account = String(value[swiftRange])
    guard account.count >= 8 else { return "" }
    return "\(account.prefix(3))******\(account.suffix(3))"
}

private func primaryCoreGraphicsBounds(pid: pid_t) -> Bounds? {
    let rows = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID)
        as? [[String: Any]] ?? []
    return rows.compactMap { row -> Bounds? in
        let owner = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
        let layer = (row[kCGWindowLayer as String] as? NSNumber)?.intValue
        guard owner == pid, layer == 0,
              let raw = row[kCGWindowBounds as String] as? [String: Any],
              let x = (raw["X"] as? NSNumber)?.doubleValue,
              let y = (raw["Y"] as? NSNumber)?.doubleValue,
              let width = (raw["Width"] as? NSNumber)?.doubleValue,
              let height = (raw["Height"] as? NSNumber)?.doubleValue else {
            return nil
        }
        return Bounds(x: x, y: y, width: width, height: height)
    }.max { left, right in
        left.width * left.height < right.width * right.height
    }
}

private func primaryCoreGraphicsWindowID(pid: pid_t) -> CGWindowID? {
    let rows = CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID)
        as? [[String: Any]] ?? []
    return rows.compactMap { row -> (CGWindowID, Double)? in
        let owner = (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
        let layer = (row[kCGWindowLayer as String] as? NSNumber)?.intValue
        let number = (row[kCGWindowNumber as String] as? NSNumber)?.uint32Value
        guard owner == pid, layer == 0, let number,
              let raw = row[kCGWindowBounds as String] as? [String: Any],
              let width = (raw["Width"] as? NSNumber)?.doubleValue,
              let height = (raw["Height"] as? NSNumber)?.doubleValue else {
            return nil
        }
        return (CGWindowID(number), width * height)
    }.max { left, right in left.1 < right.1 }?.0
}

private func normalizeFounderWindowForAction(_ window: AXUIElement) -> Bool {
    guard let current = bounds(of: window) else { return false }
    let display = CGDisplayBounds(CGMainDisplayID())
    let fullyVisible = current.x >= display.minX
        && current.y >= display.minY
        && current.x + current.width <= display.maxX
        && current.y + current.height <= display.maxY
    if fullyVisible { return true }
    guard current.width <= display.width,
          current.height <= display.height else { return false }
    var target = CGPoint(
        x: display.minX,
        y: display.minY + min(31, max(0, display.height - current.height))
    )
    guard let value = AXValueCreate(.cgPoint, &target),
          AXUIElementSetAttributeValue(
            window,
            kAXPositionAttribute as CFString,
            value
          ) == .success else { return false }
    usleep(180_000)
    guard let final = bounds(of: window) else { return false }
    return final.x >= display.minX
        && final.y >= display.minY
        && final.x + final.width <= display.maxX
        && final.y + final.height <= display.maxY
}

private struct OCRToken: Codable {
    let text: String
    let confidence: Float
    let bounds: Bounds
}

private let minimumCriticalOCRConfidence: Float = 0.50

private func captureFounderWindow(
    pid: pid_t,
    windowBounds: Bounds
) -> (CGImage, Bounds)? {
    guard let windowID = primaryCoreGraphicsWindowID(pid: pid),
          let image = CGWindowListCreateImage(
            .null,
            .optionIncludingWindow,
            windowID,
            [.boundsIgnoreFraming, .bestResolution]
          ) else {
        return nil
    }
    return (image, windowBounds)
}

private func recognizeText(
    image: CGImage,
    screenBounds: Bounds,
    smallCell: Bool = false
) -> [OCRToken] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["zh-Hans", "en-US"]
    request.usesLanguageCorrection = false
    if smallCell { request.minimumTextHeight = 0 }
    let handler = VNImageRequestHandler(cgImage: image, options: [:])
    guard (try? handler.perform([request])) != nil else { return [] }
    return (request.results ?? []).compactMap { observation in
        guard let candidate = observation.topCandidates(1).first else { return nil }
        let box = observation.boundingBox
        return OCRToken(
            text: candidate.string.trimmingCharacters(in: .whitespacesAndNewlines),
            confidence: candidate.confidence,
            bounds: Bounds(
                x: screenBounds.x + Double(box.minX) * screenBounds.width,
                y: screenBounds.y + Double(1 - box.maxY) * screenBounds.height,
                width: Double(box.width) * screenBounds.width,
                height: Double(box.height) * screenBounds.height
            )
        )
    }.filter { !$0.text.isEmpty }
}

private func recognizeTableText(
    image: CGImage, screenBounds: Bounds, shapes: [TableShape]
) -> [OCRToken] {
    return recoverMissingTableText(image: image, screenBounds: screenBounds, shapes: shapes,
        initialTokens: recognizeText(image: image, screenBounds: screenBounds))
}

private func matchingPositionCellNumbers(_ original: String, _ recovered: String, title: String) -> Bool {
    func parse(_ value: String) -> Decimal? {
        var text = value.trimmingCharacters(in: .whitespacesAndNewlines)
        // Position prices have four decimal places. Do not interpret arbitrary
        // commas as decimals or silently remove unrecognized characters.
        if title == "当前价", text.range(of: #"^[0-9]+,[0-9]{4}$"#, options: .regularExpression) != nil {
            text = text.replacingOccurrences(of: ",", with: ".")
        }
        guard text.range(of: #"^[0-9]+(?:\.[0-9]+)?$"#, options: .regularExpression) != nil else { return nil }
        return Decimal(string: text, locale: Locale(identifier: "en_US_POSIX"))
    }
    guard let old = parse(original), let fresh = parse(recovered) else { return false }
    return old == fresh
}

private func strictGridOrderPrice(_ raw: String) -> Decimal? {
    let compact = raw.components(separatedBy: .whitespacesAndNewlines).joined()
    // A second punctuation glyph (for example "0.，5500") is not a price.
    // Keep the fractional width flexible for historical grids; the Python
    // table validator remains the final authority for each readback.
    guard compact.range(of: #"^[0-9]+[.,][0-9]+$"#,
                        options: .regularExpression) != nil else { return nil }
    return Decimal(string: compact.replacingOccurrences(of: ",", with: "."),
                   locale: Locale(identifier: "en_US_POSIX"))
}

private func uniqueOrderPriceCandidateIndex(_ readings: [String?]) -> Int? {
    var selected: (index: Int, price: Decimal)?
    for (index, reading) in readings.enumerated() {
        guard let reading, let price = strictGridOrderPrice(reading) else { continue }
        if let selected, selected.price != price { return nil }
        if selected == nil { selected = (index, price) }
    }
    return selected?.index
}

private func agreedTradePriceCandidateIndex(original: String, readings: [String?]) -> Int? {
    guard let old = strictGridOrderPrice(original), old > 0,
          readings.count == 2, let first = readings[0], let second = readings[1],
          let left = strictGridOrderPrice(first), let right = strictGridOrderPrice(second),
          left == old, right == old else { return nil }
    return 0
}

private func strictGridQuantity(_ raw: String) -> Decimal? {
    let text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
    guard text.range(of: #"^[0-9]+(?:\.0+)?$"#, options: .regularExpression) != nil else { return nil }
    return Decimal(string: text, locale: Locale(identifier: "en_US_POSIX"))
}

private func agreedQuantityCandidateIndex(original: String, readings: [String?]) -> Int? {
    // Two enlarged reads must independently prove the same exact integer.
    // A valid original value must agree too; punctuation is never stripped.
    guard readings.count == 2, let first = readings[0], let second = readings[1],
          let left = strictGridQuantity(first), let right = strictGridQuantity(second),
          left == right else { return nil }
    if let old = strictGridQuantity(original) {
        if old != left { return nil }
    } else if original.trimmingCharacters(in: .whitespacesAndNewlines)
        .range(of: #"^[0-9]+\.$"#, options: .regularExpression) == nil {
        // Preserve other original formats, including locale quantities which
        // Python may validly interpret. Only the observed trailing-dot defect
        // is eligible for this malformed-original recovery.
        return nil
    }
    return 0
}

private func recoverMissingTableText(
    image: CGImage, screenBounds: Bounds, shapes: [TableShape], initialTokens: [OCRToken]
) -> [OCRToken] {
    var tokens = initialTokens
    guard shapes.count == 1, shapes[0].auditComplete,
          let rows = shapes[0].rowBounds, let columns = shapes[0].columns,
          rows.count == shapes[0].rowCount,
          screenBounds.width > 0, screenBounds.height > 0 else { return tokens }
    let positionNumbers: Set<String> = ["当前价", "证券数量", "可卖数量"]
    let required: Set<String> = ["证券代码", "买卖标志", "状态说明", "委托价格", "委托数量", "委托编号", "成交编号", "成交数量", "成交价格", "当前价", "证券数量", "可卖数量"]
    for row in rows {
        for column in columns where required.contains(column.title) {
            guard let bounds = column.bounds else { continue }
            let cell = Bounds(x: bounds.x, y: row.y, width: bounds.width, height: row.height)
            func inside(_ token: OCRToken) -> Bool {
                let x = token.bounds.x + token.bounds.width / 2
                let y = token.bounds.y + token.bounds.height / 2
                return x >= cell.x && x <= cell.x + cell.width
                    && y >= cell.y && y <= cell.y + cell.height
            }
            let existing = tokens.filter(inside).sorted { $0.bounds.x < $1.bounds.x }
            // Preserve the old empty-quantity behavior. This recovery applies
            // only to an observed nonempty low-confidence filled quantity.
            if column.title == "成交数量" && existing.isEmpty { continue }
            // A low-confidence holding value needs an independent cell crop
            // that agrees numerically; already-proven values remain untouched.
            let recheckPosition = positionNumbers.contains(column.title)
                && existing.contains { $0.confidence < minimumCriticalOCRConfidence }
            let malformedOrderPrice = column.title == "委托价格"
                && !existing.isEmpty
                && strictGridOrderPrice(existing.map(\.text).joined()) == nil
            let recheckFilledQuantity = column.title == "成交数量" && !existing.isEmpty
                && existing.contains { $0.confidence < minimumCriticalOCRConfidence }
            let recheckTradePrice = column.title == "成交价格" && !existing.isEmpty
                && existing.contains { $0.confidence < minimumCriticalOCRConfidence }
            // Trade prices only recover an already valid positive original.
            // Missing/malformed prices do not gain single-crop authority.
            if column.title == "成交价格" && !recheckTradePrice { continue }
            guard existing.isEmpty || recheckPosition || malformedOrderPrice || recheckFilledQuantity || recheckTradePrice else { continue }
            let rect = CGRect(x: (cell.x - screenBounds.x) * Double(image.width) / screenBounds.width,
                y: (cell.y - screenBounds.y) * Double(image.height) / screenBounds.height,
                width: cell.width * Double(image.width) / screenBounds.width,
                height: cell.height * Double(image.height) / screenBounds.height).integral
            guard CGRect(x: 0, y: 0, width: image.width, height: image.height).contains(rect),
                  let crop = image.cropping(to: rect) else { continue }
            func recapture(scale: Int) -> [OCRToken]? {
                guard let context = CGContext(data: nil,
                    width: crop.width * scale, height: crop.height * scale,
                    bitsPerComponent: 8, bytesPerRow: 0,
                    space: CGColorSpaceCreateDeviceRGB(),
                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return nil }
                context.interpolationQuality = .high
                context.draw(crop, in: CGRect(x: 0, y: 0,
                    width: crop.width * scale, height: crop.height * scale))
                guard let enlarged = context.makeImage() else { return nil }
                return recognizeText(image: enlarged, screenBounds: cell, smallCell: true)
            }
            if malformedOrderPrice || recheckFilledQuantity || recheckTradePrice {
                let captures = [recapture(scale: 3), recapture(scale: 4)]
                let readings: [String?] = captures.map { recovered in
                    guard let recovered, !recovered.isEmpty,
                          recovered.allSatisfy({ inside($0) && $0.confidence >= minimumCriticalOCRConfidence })
                    else { return nil }
                    return recovered.sorted { $0.bounds.x < $1.bounds.x }.map(\.text).joined()
                }
                let selected: Int?
                if recheckTradePrice {
                    selected = agreedTradePriceCandidateIndex(original: existing.map(\.text).joined(), readings: readings)
                } else if recheckFilledQuantity {
                    selected = agreedQuantityCandidateIndex(original: existing.map(\.text).joined(), readings: readings)
                } else {
                    selected = uniqueOrderPriceCandidateIndex(readings)
                }
                guard let selected,
                      let recovered = captures[selected] else { continue }
                tokens.removeAll(where: inside)
                tokens.append(contentsOf: recovered)
                continue
            }
            guard let recovered = recapture(scale: 3) else { continue }
            if !recovered.isEmpty && recovered.allSatisfy({ inside($0) && $0.confidence >= minimumCriticalOCRConfidence }) {
                if recheckPosition {
                    let oldValue = existing.map(\.text).joined()
                    let newValue = recovered.sorted { $0.bounds.x < $1.bounds.x }.map(\.text).joined()
                    guard matchingPositionCellNumbers(oldValue, newValue, title: column.title) else { continue }
                    tokens.removeAll(where: inside)
                }
                tokens.append(contentsOf: recovered)
            }
        }
    }
    return tokens
}

private func redactedOCRLine(_ value: String) -> String {
    guard let regex = try? NSRegularExpression(pattern: #"\d{8,20}"#) else {
        return value
    }
    let range = NSRange(value.startIndex..<value.endIndex, in: value)
    return regex.stringByReplacingMatches(
        in: value,
        range: range,
        withTemplate: "***"
    )
}

private func normalizedHeader(_ value: String) -> String {
    return value
        .replacingOccurrences(of: "↓", with: "")
        .replacingOccurrences(of: "↑", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
}

private func summaryNumber(_ value: String) -> String? {
    let normalized = value
        .trimmingCharacters(in: CharacterSet(charactersIn: " \t\r\n:："))
        .replacingOccurrences(of: ",", with: "")
    guard normalized.range(
        of: #"^[+-]?\d+(?:\.\d+)?$"#,
        options: .regularExpression
    ) != nil else { return nil }
    return normalized
}

private func querySummaryValues(_ tokens: [OCRToken]) -> [String: String] {
    let labels = ["余额", "可用", "可取", "股票市值", "资产", "盈亏"]
    var values: [String: String] = [:]
    for label in labels {
        let escaped = NSRegularExpression.escapedPattern(for: label)
        guard let embeddedRegex = try? NSRegularExpression(
            pattern: "\(escaped)(?:资金)?\\s*[:：;；]{0,2}\\s*([+-]?\\d+(?:\\.\\d+)?)"
        ) else { continue }
        for token in tokens {
            let rendered = token.text.replacingOccurrences(of: ",", with: "")
            let range = NSRange(
                rendered.startIndex..<rendered.endIndex,
                in: rendered
            )
            guard let match = embeddedRegex.firstMatch(in: rendered, range: range),
                  match.numberOfRanges == 2,
                  let valueRange = Range(match.range(at: 1), in: rendered) else {
                continue
            }
            values[label] = String(rendered[valueRange])
            break
        }
        if values[label] != nil { continue }

        let labelTokens = tokens.filter { token in
            token.text.contains(label)
                && labels.filter { token.text.contains($0) }.count == 1
        }
        var best: (gap: Double, value: String)?
        for labelToken in labelTokens {
            let labelCenterY = labelToken.bounds.y + labelToken.bounds.height / 2
            let labelRight = labelToken.bounds.x + labelToken.bounds.width
            for valueToken in tokens {
                guard let number = summaryNumber(valueToken.text) else { continue }
                let valueCenterY = valueToken.bounds.y + valueToken.bounds.height / 2
                let verticalTolerance = max(
                    4,
                    max(labelToken.bounds.height, valueToken.bounds.height)
                )
                guard abs(labelCenterY - valueCenterY) <= verticalTolerance else {
                    continue
                }
                let gap = valueToken.bounds.x - labelRight
                let maximumGap = max(160, labelToken.bounds.width * 4)
                guard gap >= -2, gap <= maximumGap else { continue }
                if best == nil || gap < best!.gap {
                    best = (gap, number)
                }
            }
        }
        if let best { values[label] = best.value }
    }
    return values
}

private func queryRequiredHeaders(_ kind: String) -> Set<String> {
    switch kind {
    case "positions":
        return ["证券代码", "证券数量", "可卖数量", "当前价"]
    case "today-orders", "history-orders":
        return ["证券代码", "委托时间", "买卖标志", "状态说明", "委托价格", "委托数量", "委托编号", "成交数量"]
    case "today-trades", "history-trades":
        return ["证券代码", "成交时间", "买卖标志", "成交价格", "成交数量", "成交编号", "委托编号"]
    case "funds":
        return ["资金帐号", "资金余额", "可用资金", "总资产"]
    default:
        return []
    }
}

private func queryCellText(title: String, fragments: [String]) -> String {
    let value = fragments.joined(separator: " ")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    // A single AX cell can contain multiple Vision word fragments. Numeric
    // identifiers have no word separators; preserve every recognized digit.
    if ["证券代码", "委托编号", "成交编号"].contains(title),
       value.range(of: #"^[0-9\s]+$"#, options: .regularExpression) != nil {
        return value.components(separatedBy: .whitespacesAndNewlines).joined()
    }
    return value
}

private func structuredQueryReadback(
    kind: String,
    tokens: [OCRToken],
    tableShapes: [TableShape],
    navigationLabelCount: Int,
    navigationClickMode: String
) -> QueryReadback {
    guard tableShapes.count == 1,
          tableShapes[0].auditComplete,
          let rawColumns = tableShapes[0].columns,
          let rowBounds = tableShapes[0].rowBounds,
          rowBounds.count == tableShapes[0].rowCount else {
        return QueryReadback(
            kind: kind,
            captureProven: true,
            navigationLabelCount: navigationLabelCount,
            navigationClickMode: navigationClickMode,
            headers: [],
            rows: [],
            summaryValues: [:],
            rowCount: 0,
            parsingProven: false,
            emptyStateProven: false,
            criticalConfidenceFloor: minimumCriticalOCRConfidence,
            criticalConfidenceProven: false,
            minimumCriticalConfidenceObserved: nil,
            lowConfidenceCriticalHeaders: [],
            ocrLineCount: tokens.count,
            observedAt: isoTimestamp()
        )
    }
    let columns = rawColumns.compactMap { column -> TableColumn? in
        let title = normalizedHeader(column.title)
        guard !title.isEmpty, column.bounds != nil else { return nil }
        return TableColumn(title: title, bounds: column.bounds)
    }
    let headers = columns.map(\.title)
    let required = queryRequiredHeaders(kind)
    var criticalConfidenceProven = true
    var criticalConfidences: [Float] = []
    var lowConfidenceCriticalHeaders = Set<String>()
    var rows: [[String: String]] = []
    var cellConfidences: [[String: Float]] = []
    for row in rowBounds {
        let rowTokens = tokens.filter { token in
            let centerY = token.bounds.y + token.bounds.height / 2
            return centerY >= row.y - 2 && centerY <= row.y + row.height + 2
        }
        var values: [String: String] = [:]
        var rowConfidences: [String: Float] = [:]
        for column in columns {
            guard let columnBounds = column.bounds else { continue }
            let cellTokens = rowTokens.filter { token in
                let centerX = token.bounds.x + token.bounds.width / 2
                return centerX >= columnBounds.x - 2
                    && centerX <= columnBounds.x + columnBounds.width + 2
            }.sorted { $0.bounds.x < $1.bounds.x }
            if required.contains(column.title),
               !cellTokens.isEmpty {
                rowConfidences[column.title] = cellTokens.map(\.confidence).min()
                criticalConfidences.append(
                    contentsOf: cellTokens.map(\.confidence)
                )
                if cellTokens.contains(where: {
                    $0.confidence < minimumCriticalOCRConfidence
                }) {
                    criticalConfidenceProven = false
                    lowConfidenceCriticalHeaders.insert(column.title)
                }
            }
            var value = queryCellText(title: column.title, fragments: cellTokens.map(\.text))
            if ["股东代码", "资金帐号"].contains(column.title) {
                value = redactedOCRLine(value)
            }
            values[column.title] = value
        }
        if values.values.contains(where: { !$0.isEmpty }) {
            rows.append(values)
            cellConfidences.append(rowConfidences)
        }
    }
    let headerSet = Set(headers)
    let headersProven = required.isSubset(of: headerSet)
    let emptyMessage = tokens.contains {
        $0.text.contains("没有相应的查询信息")
            && $0.confidence >= minimumCriticalOCRConfidence
    }
    let emptyStateProven = rowBounds.isEmpty && emptyMessage && headersProven
    let parsingProven = headersProven
        && criticalConfidenceProven
        && (emptyStateProven || rows.count == rowBounds.count)
    return QueryReadback(
        kind: kind,
        captureProven: true,
        navigationLabelCount: navigationLabelCount,
        navigationClickMode: navigationClickMode,
        headers: headers,
        rows: rows,
        summaryValues: querySummaryValues(tokens.filter {
            $0.confidence >= minimumCriticalOCRConfidence
        }),
        rowCount: rows.count,
        parsingProven: parsingProven,
        emptyStateProven: emptyStateProven,
        criticalConfidenceFloor: minimumCriticalOCRConfidence,
        criticalConfidenceProven: criticalConfidenceProven,
        minimumCriticalConfidenceObserved: criticalConfidences.min(),
        lowConfidenceCriticalHeaders: lowConfidenceCriticalHeaders.sorted(),
        ocrLineCount: tokens.count,
        observedAt: isoTimestamp(),
        criticalCellConfidences: cellConfidences,
        structuralParsingProven: headersProven && (emptyStateProven || rows.count == rowBounds.count)
    )
}

private func pointForSubstring(_ needle: String, in token: OCRToken) -> CGPoint? {
    guard let range = token.text.range(of: needle), !token.text.isEmpty else {
        return nil
    }
    let total = Double(token.text.count)
    let prefix = Double(token.text[..<range.lowerBound].count)
    let length = Double(token.text[range].count)
    return CGPoint(
        x: token.bounds.x + token.bounds.width * ((prefix + length / 2) / total),
        y: token.bounds.y + token.bounds.height / 2
    )
}

private func guardedNavigationPoint(
    label: String,
    tokens: [OCRToken],
    window: Bounds,
    expectedNormalizedX: Double,
    normalizedYRange: ClosedRange<Double>
) -> (point: CGPoint?, count: Int) {
    let candidates = tokens.filter { token in
        let centerY = token.bounds.y + token.bounds.height / 2
        let normalizedY = (centerY - window.y) / window.height
        let minimumX = (token.bounds.x - window.x) / window.width
        let maximumX = (
            token.bounds.x + token.bounds.width - window.x
        ) / window.width
        return token.text.contains(label)
            && token.confidence >= 0.15
            && normalizedYRange.contains(normalizedY)
            && minimumX - 0.02 <= expectedNormalizedX
            && maximumX + 0.02 >= expectedNormalizedX
    }
    guard candidates.count == 1 else { return (nil, candidates.count) }
    return (pointForSubstring(label, in: candidates[0]), 1)
}

private func guardedTopNavigationPoint(
    label: String,
    tokens: [OCRToken],
    window: Bounds
) -> (point: CGPoint?, count: Int) {
    let expectedX = [
        "买入": 0.083,
        "卖出": 0.164,
        "撤单": 0.402,
        "查询": 0.482,
    ][label]
    guard let expectedX else { return (nil, 0) }
    return guardedNavigationPoint(
        label: label,
        tokens: tokens,
        window: window,
        expectedNormalizedX: expectedX,
        normalizedYRange: 0.025...0.065
    )
}

private func guardedQueryNavigationPoint(
    label: String,
    kind: String,
    surfaceState: String,
    tokens: [OCRToken],
    window: Bounds
) -> (point: CGPoint?, count: Int) {
    let expectedX: Double
    switch kind {
    case "positions": expectedX = 0.088
    case "today-orders": expectedX = 0.168
    case "today-trades": expectedX = 0.245
    case "history-orders": expectedX = 0.428
    case "history-trades": expectedX = 0.515
    case "funds": expectedX = surfaceState == "query_only" ? 0.863 : 0.402
    default: return (nil, 0)
    }
    return guardedNavigationPoint(
        label: label,
        tokens: tokens,
        window: window,
        expectedNormalizedX: expectedX,
        normalizedYRange: surfaceState == "query_only"
            ? 0.055...0.105 : 0.35...0.55
    )
}

private func guardedHistoryRefreshPoint(
    tokens: [OCRToken],
    window: Bounds
) -> (point: CGPoint?, count: Int) {
    let candidates = tokens.filter { token in
        let centerX = token.bounds.x + token.bounds.width / 2
        let centerY = token.bounds.y + token.bounds.height / 2
        let normalizedX = (centerX - window.x) / window.width
        let normalizedY = (centerY - window.y) / window.height
        return token.text.trimmingCharacters(in: .whitespacesAndNewlines) == "查询"
            && token.confidence >= 0.25
            && (0.29...0.36).contains(normalizedX)
            && (0.075...0.13).contains(normalizedY)
    }
    guard candidates.count == 1 else { return (nil, candidates.count) }
    return (pointForSubstring("查询", in: candidates[0]), 1)
}

private func queryNavigationTokens(
    _ tokens: [OCRToken],
    label: String,
    windowBounds: Bounds
) -> [OCRToken] {
    return tokens.filter { token in
        let centerX = token.bounds.x + token.bounds.width / 2
        let centerY = token.bounds.y + token.bounds.height / 2
        let normalizedX = (centerX - windowBounds.x) / windowBounds.width
        let normalizedY = (centerY - windowBounds.y) / windowBounds.height
        return token.text.contains(label)
            && token.confidence >= 0.25
            && (0.0...0.95).contains(normalizedX)
            && (0.015...0.65).contains(normalizedY)
    }
}

private struct HistoryDateRange: Equatable {
    let start: String
    let end: String
}

private func capturedQueryReadback(
    kind: String,
    observation: Observation
) -> QueryReadback? {
    let isHistory = ["history-orders", "history-trades"].contains(kind)
    let historyDatesBefore = isHistory ? observedHistoryDates(observation) : nil
    guard let running = observation.runningApplication,
          let windowBounds = observation.receipt.windowBounds,
          let capture = captureFounderWindow(
            pid: running.processIdentifier,
            windowBounds: windowBounds
          ) else {
        return nil
    }
    let tokens = recognizeTableText(
        image: capture.0,
        screenBounds: capture.1,
        shapes: observation.receipt.tableShapes
    )
    var readback = structuredQueryReadback(
        kind: kind,
        tokens: tokens,
        tableShapes: observation.receipt.tableShapes,
        navigationLabelCount: 1,
        navigationClickMode: "ocr_guarded_coordinate"
    )
    if isHistory,
       let dates = historyDatesBefore,
       let after = observedHistoryDates(observation),
       dates == after {
        let counts = tokens.compactMap { token -> Int? in
            let x = (token.bounds.x + token.bounds.width / 2 - windowBounds.x) / windowBounds.width
            let y = (token.bounds.y + token.bounds.height / 2 - windowBounds.y) / windowBounds.height
            let text = token.text.components(separatedBy: .whitespacesAndNewlines).joined()
            guard token.confidence >= minimumCriticalOCRConfidence,
                  (0.32...0.55).contains(x), (0.075...0.13).contains(y),
                  text.range(of: #"^共[0-9]{1,6}条$"#, options: .regularExpression) != nil else { return nil }
            return Int(text.dropFirst().dropLast())
        }
        if counts.count == 1, let total = counts.first {
            let table = observation.receipt.tableShapes.first
            let visibleRows = table?.rowBounds ?? []
            func contains(_ outer: Bounds, _ inner: Bounds) -> Bool {
                inner.x >= outer.x && inner.y >= outer.y
                    && inner.x + inner.width <= outer.x + outer.width
                    && inner.y + inner.height <= outer.y + outer.height
            }
            let rowsVisible = table?.bounds.map { viewport in
                visibleRows.allSatisfy { contains(viewport, $0) && contains(windowBounds, $0) }
            } ?? false
            let dateColumn = kind == "history-orders" ? "委托日期" : "成交日期"
            let rowDatesBound = dates.start == dates.end && readback.rows.allSatisfy {
                $0[dateColumn]?.trimmingCharacters(in: .whitespacesAndNewlines)
                    == dates.start.replacingOccurrences(of: "-", with: "")
            }
            // An unchanged empty table has no response-binding witness. It
            // cannot prove that an asynchronous refresh completed for this range.
            readback.historyScope = HistoryScope(kind: kind, startDate: dates.start, endDate: dates.end,
                dateControlsProven: true,
                allPagesCaptured: total > 0 && rowDatesBound
                    && readback.structuralParsingProven == true && rowsVisible
                    && total == readback.rows.count && total == visibleRows.count,
                totalRowCount: total, observedAt: readback.observedAt)
        }
    }
    return readback
}

private func observedHistoryDates(_ observation: Observation) -> HistoryDateRange? {
    guard let window = observation.primaryWindow, let windowBounds = observation.receipt.windowBounds else { return nil }
    var controls: [(Bounds, String)] = []
    var visited = 0
    var complete = true
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone(identifier: "Asia/Shanghai")
    formatter.dateFormat = "yyyy-MM-dd"
    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= maximumDepth, visited < maximumNodes else { complete = false; return }
        visited += 1
        if stringAttribute(element, kAXRoleAttribute) == "AXDateTimeArea",
           let box = bounds(of: element) {
            let y = (box.y + box.height / 2 - windowBounds.y) / windowBounds.height
            let x = (box.x + box.width / 2 - windowBounds.x) / windowBounds.width
            if (0.075...0.13).contains(y), (0.08...0.32).contains(x),
               let value = attribute(element, kAXValueAttribute) {
                if let date = value as? Date {
                    controls.append((box, formatter.string(from: date)))
                } else if let text = value as? String,
                          text.range(of: #"^[0-9]{4}/[0-9]{1,2}/[0-9]{1,2}$"#, options: .regularExpression) != nil {
                    let input = DateFormatter()
                    input.locale = formatter.locale
                    input.timeZone = formatter.timeZone
                    input.dateFormat = "yyyy/M/d"
                    input.isLenient = false
                    if let date = input.date(from: text) { controls.append((box, formatter.string(from: date))) }
                }
            }
        }
        for child in (attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []) { walk(child, depth: depth + 1) }
    }
    walk(window, depth: 0)
    controls.sort { $0.0.x < $1.0.x }
    guard complete, controls.count == 2,
          controls[0].0.x + controls[0].0.width < controls[1].0.x,
          abs(controls[0].0.y - controls[1].0.y) < 3 else { return nil }
    return HistoryDateRange(start: controls[0].1, end: controls[1].1)
}

private func sameWindowBounds(_ left: Bounds?, _ right: Bounds?) -> Bool {
    guard let left, let right else { return false }
    return left.x == right.x && left.y == right.y && left.width == right.width && left.height == right.height
}

private func historyDateArrowPoints(_ element: AXUIElement, window: Bounds) -> (day: CGPoint, up: CGPoint, down: CGPoint)? {
    let steppers = (attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? [])
        .filter { stringAttribute($0, kAXRoleAttribute) == "AXIncrementor" }
    guard steppers.count == 1, let control = bounds(of: element),
          let stepper = bounds(of: steppers[0]) else { return nil }
    let arrows = (attribute(steppers[0], kAXChildrenAttribute) as? [AXUIElement] ?? [])
        .filter { stringAttribute($0, kAXRoleAttribute) == "AXButton" }
    let increment = arrows.filter { stringAttribute($0, kAXSubroleAttribute) == "AXIncrementArrow" }
    let decrement = arrows.filter { stringAttribute($0, kAXSubroleAttribute) == "AXDecrementArrow" }
    func contains(_ outer: Bounds, _ inner: Bounds) -> Bool {
        return inner.width > 0 && inner.height > 0 && inner.x >= outer.x && inner.y >= outer.y
            && inner.x + inner.width <= outer.x + outer.width
            && inner.y + inner.height <= outer.y + outer.height
    }
    guard increment.count == 1, decrement.count == 1,
          let up = bounds(of: increment[0]), let down = bounds(of: decrement[0]),
          // NSDatePicker's AX text bounds omit the stepper's outer bezel.
          contains(window, control), contains(window, stepper),
          contains(Bounds(x: control.x - 8, y: control.y - 8,
                          width: control.width + 16, height: control.height + 16), stepper),
          stepper.x >= control.x + control.width * 0.7,
          contains(stepper, up), contains(stepper, down),
          up.y + up.height <= down.y else { return nil }
    // In this APP's yyyy/M/d picker the day is immediately left of the
    // stepper. Select it explicitly; a retained year/month selection can
    // clamp at the maximum date and cannot be reversed to the target.
    let day = CGPoint(x: stepper.x - min(16, control.height * 0.8),
                      y: control.y + control.height / 2)
    guard day.x > control.x, day.x < stepper.x,
          day.y >= control.y, day.y <= control.y + control.height else { return nil }
    return (day, CGPoint(x: up.x + up.width / 2, y: up.y + up.height / 2),
            CGPoint(x: down.x + down.width / 2, y: down.y + down.height / 2))
}

private func setHistoryDates(_ observation: Observation, target: String, fingerprint: String) -> Bool {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = TimeZone(identifier: "Asia/Shanghai")
    formatter.dateFormat = "yyyy-MM-dd"
    formatter.isLenient = false
    guard let date = formatter.date(from: target), formatter.string(from: date) == target,
          let window = observation.primaryWindow,
          let windowBounds = observation.receipt.windowBounds,
          let pid = observation.runningApplication?.processIdentifier,
          observation.receipt.tradeAccountFingerprint == fingerprint,
          observation.receipt.tradeAccountFingerprintCount == 1,
          observedHistoryDates(observation) != nil else { return false }
    var controls: [(AXUIElement, Bounds)] = []
    var visited = 0
    var complete = true
    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= maximumDepth, visited < maximumNodes else { complete = false; return }
        visited += 1
        if stringAttribute(element, kAXRoleAttribute) == "AXDateTimeArea", let box = bounds(of: element) {
            let x = (box.x + box.width / 2 - windowBounds.x) / windowBounds.width
            let y = (box.y + box.height / 2 - windowBounds.y) / windowBounds.height
            if (0.075...0.13).contains(y), (0.08...0.32).contains(x) { controls.append((element, box)) }
        }
        for child in (attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []) { walk(child, depth: depth + 1) }
    }
    walk(window, depth: 0)
    controls.sort { $0.1.x < $1.1.x }
    guard complete, controls.count == 2,
          controls[0].1.x + controls[0].1.width < controls[1].1.x,
          abs(controls[0].1.y - controls[1].1.y) < 3,
          controls.allSatisfy({ isSettable($0.0, kAXValueAttribute) }) else { return false }
    func stillBound() -> Bool {
        let current = observe(command: "read-query")
        return current.runningApplication?.processIdentifier == pid
            && current.receipt.appActive && current.receipt.screenLocked == false
            && current.receipt.tradeAccountFingerprintCount == 1
            && current.receipt.tradeAccountFingerprint == fingerprint
            && current.primaryWindow.map { CFEqual($0, window) } == true
            && sameWindowBounds(current.receipt.windowBounds, windowBounds)
            && observedHistoryDates(current) != nil
    }
    func clickBoundDatePoint(
        _ element: AXUIElement, expected: (day: CGPoint, up: CGPoint, down: CGPoint), target: CGPoint
    ) -> Bool {
        guard stillBound(), let fresh = historyDateArrowPoints(element, window: windowBounds),
              fresh.day == expected.day, fresh.up == expected.up, fresh.down == expected.down else { return false }
        return postSingleLeftClick(at: target)
    }
    func waitForValue(_ element: AXUIElement, matching: (CFTypeRef) -> Bool) -> Bool {
        // The native click returns before NSDatePicker processes its action.
        // Poll only the readback; never repeat a control action or query.
        for _ in 0..<20 {
            guard stillBound() else { return false }
            if let value = attribute(element, kAXValueAttribute), matching(value) { return true }
            usleep(25_000)
        }
        return false
    }
    for (element, _) in controls {
        guard stillBound() else { return false }
        guard let arrows = historyDateArrowPoints(element, window: windowBounds) else { return false }
        let oldValue = attribute(element, kAXValueAttribute)
        let value: CFTypeRef
        if oldValue is Date { value = date as NSDate }
        else if oldValue is String {
            let wire = DateFormatter()
            wire.locale = formatter.locale; wire.timeZone = formatter.timeZone
            wire.dateFormat = "yyyy/M/d"
            value = wire.string(from: date) as CFString
        } else { return false }
        guard AXUIElementSetAttributeValue(element, kAXValueAttribute as CFString, value) == .success else { return false }
        // NSDatePicker's AX setter updates its display but bypasses the APP's
        // query-model action. A reversible native step commits that model.
        // No query occurs at the intermediate date; both endpoints must be
        // restored and read back before the caller can press query.
        // This APP advertises AXIncrement/AXPress but returns
        // attributeUnsupported. Click only the uniquely AX-bound arrows.
        guard let assigned = attribute(element, kAXValueAttribute),
              clickBoundDatePoint(element, expected: arrows, target: arrows.day),
              // Step backwards first so today's maximum date also works.
              clickBoundDatePoint(element, expected: arrows, target: arrows.down),
              waitForValue(element, matching: { !CFEqual(assigned, $0) }),
              clickBoundDatePoint(element, expected: arrows, target: arrows.up),
              waitForValue(element, matching: { CFEqual(assigned, $0) }) else { return false }
    }
    let after = observe(command: "read-query")
    return after.runningApplication?.processIdentifier == pid
        && after.receipt.tradeAccountFingerprintCount == 1
        && after.receipt.tradeAccountFingerprint == fingerprint
        && after.primaryWindow.map { CFEqual($0, window) } == true
        && observedHistoryDates(after) == HistoryDateRange(start: target, end: target)
}

private func emptyCapabilities() -> Capabilities {
    return Capabilities(
        probe: true,
        focusUnlock: false,
        keychainUnlockCandidate: false,
        focusClientLoginCaptcha: false,
        keychainClientLoginFillCandidate: false,
        prepare: false,
        submit: false,
        cancel: false,
        readPositionValues: false,
        unattendedRecoveryProven: false
    )
}

private func emptyReceipt(command: String, status: String, reason: String) -> Receipt {
    return Receipt(
        schemaVersion: schemaVersion,
        helperVersion: helperVersion,
        command: command,
        status: status,
        reason: reason,
        appRunning: false,
        appActive: false,
        appHidden: false,
        screenLocked: false,
        accessibilityTrusted: AXIsProcessTrusted(),
        windowCount: 0,
        mainWindowAvailable: false,
        focusedWindowAvailable: false,
        windowReadError: 0,
        windowBounds: nil,
        surfaceState: status,
        side: "unknown",
        nodeCount: 0,
        roleCounts: [:],
        markers: [],
        secureFieldCount: 0,
        confirmButtonCount: 0,
        guardedConfirmAvailable: false,
        unlockFailureCategory: nil,
        unlockRemainingAttempts: nil,
        secureFieldClearedBeforeSet: nil,
        settableTextFieldCount: 0,
        tableShapes: [],
        tradeAccountFingerprint: "",
        tradeAccountFingerprintCount: 0,
        capabilities: emptyCapabilities(),
        action: nil,
        orderReadback: nil,
        queryReadback: nil,
        cancelReadback: nil,
        resultReadback: nil,
        timingMs: 0
    )
}

private func screenLockState() -> Bool? {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else {
        return nil
    }
    if let value = session["CGSSessionScreenIsLocked"] as? NSNumber {
        return value.boolValue
    }
    if let value = session["CGSSessionScreenIsLocked"] as? Bool {
        return value
    }
    let onConsole = (session[kCGSessionOnConsoleKey as String] as? NSNumber)?.boolValue
        ?? (session[kCGSessionOnConsoleKey as String] as? Bool)
    let loginDone = (session["kCGSessionLoginDoneKey"] as? NSNumber)?.boolValue
        ?? (session["kCGSessionLoginDoneKey"] as? Bool)
    return onConsole == true && loginDone == true ? false : nil
}

private func guardedUnlockConfirmPoint(
    field: Bounds?,
    window: Bounds?
) -> CGPoint? {
    guard let field, let window, window.width > 0, window.height > 0 else {
        return nil
    }
    let normalizedX = (field.x - window.x) / window.width
    let normalizedY = (field.y - window.y) / window.height
    let normalizedWidth = field.width / window.width
    let normalizedHeight = field.height / window.height
    guard (0.35...0.60).contains(normalizedX),
          (0.25...0.55).contains(normalizedY),
          (0.06...0.25).contains(normalizedWidth),
          (0.015...0.060).contains(normalizedHeight) else {
        return nil
    }
    let point = CGPoint(
        x: field.x + min(36, field.width * 0.16),
        y: field.y + field.height + max(20, field.height * 1.05)
    )
    guard point.x >= window.x, point.x <= window.x + window.width,
          point.y >= window.y, point.y <= window.y + window.height else {
        return nil
    }
    return point
}

private func guardedUnlockConfirmButton(
    window: AXUIElement?, point: CGPoint?
) -> AXUIElement? {
    guard let window, let point else { return nil }
    var matches: [AXUIElement] = []
    var visited = 0
    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= 8, visited < 120 else { return }
        visited += 1
        if stringAttribute(element, kAXRoleAttribute) == "AXButton",
           supportsPress(element), let box = bounds(of: element),
           point.x >= box.x, point.x <= box.x + box.width,
           point.y >= box.y, point.y <= box.y + box.height {
            matches.append(element)
        }
        for child in (attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []) {
            walk(child, depth: depth + 1)
        }
    }
    walk(window, depth: 0)
    return matches.count == 1 ? matches[0] : nil
}

private func keyboardQuietForUnlock() -> Bool {
    let idle = CGEventSource.secondsSinceLastEventType(
        .combinedSessionState, eventType: .keyDown
    )
    return idle >= 0.35
}

private func postSingleLeftClick(at point: CGPoint) -> Bool {
    guard let source = CGEventSource(stateID: .combinedSessionState),
          let move = CGEvent(
            mouseEventSource: source,
            mouseType: .mouseMoved,
            mouseCursorPosition: point,
            mouseButton: .left
          ),
          let down = CGEvent(
            mouseEventSource: source,
            mouseType: .leftMouseDown,
            mouseCursorPosition: point,
            mouseButton: .left
          ),
          let up = CGEvent(
            mouseEventSource: source,
            mouseType: .leftMouseUp,
            mouseCursorPosition: point,
            mouseButton: .left
          ) else {
        return false
    }
    let originalPoint = CGEvent(source: nil)?.location
    move.post(tap: .cghidEventTap)
    usleep(30_000)
    down.post(tap: .cghidEventTap)
    usleep(30_000)
    up.post(tap: .cghidEventTap)
    if let originalPoint,
       let restore = CGEvent(
        mouseEventSource: source,
        mouseType: .mouseMoved,
        mouseCursorPosition: originalPoint,
        mouseButton: .left
       ) {
        usleep(30_000)
        restore.post(tap: .cghidEventTap)
    }
    return true
}

private func postSingleReturnKey() -> Bool {
    guard let source = CGEventSource(stateID: .combinedSessionState),
          let down = CGEvent(
            keyboardEventSource: source,
            virtualKey: 36,
            keyDown: true
          ),
          let up = CGEvent(
            keyboardEventSource: source,
            virtualKey: 36,
            keyDown: false
          ) else {
        return false
    }
    down.post(tap: .cghidEventTap)
    usleep(30_000)
    up.post(tap: .cghidEventTap)
    return true
}

private func postSingleReturnKey(to pid: pid_t) -> Bool {
    guard let source = CGEventSource(stateID: .combinedSessionState),
          let down = CGEvent(
            keyboardEventSource: source, virtualKey: 36, keyDown: true
          ),
          let up = CGEvent(
            keyboardEventSource: source, virtualKey: 36, keyDown: false
          ) else { return false }
    down.postToPid(pid)
    usleep(30_000)
    up.postToPid(pid)
    return true
}

private func dismissKnownFounderAccessoryWindow(
    _ running: NSRunningApplication
) -> Bool {
    let application = AXUIElementCreateApplication(running.processIdentifier)
    AXUIElementSetMessagingTimeout(application, messagingTimeoutSeconds)
    let windows = attribute(application, kAXWindowsAttribute)
        as? [AXUIElement] ?? []
    let matches = windows.filter {
        stringAttribute($0, kAXTitleAttribute) == "通达信键盘精灵"
    }
    guard matches.count <= 1 else { return false }
    guard let accessory = matches.first else { return true }
    guard let closeButton = elementAttribute(
        accessory,
        kAXCloseButtonAttribute
    ) else { return false }
    let closed = AXUIElementPerformAction(
        closeButton,
        kAXPressAction as CFString
    ) == .success
    if closed { usleep(150_000) }
    return closed
}

private func activateFounder(_ observation: Observation) -> Bool {
    guard let running = observation.runningApplication else { return false }
    guard dismissKnownFounderAccessoryWindow(running) else { return false }
    let process = Process()
    process.executableURL = URL(fileURLWithPath: "/usr/bin/open")
    process.arguments = ["-b", bundleIdentifier]
    process.standardOutput = FileHandle.nullDevice
    process.standardError = FileHandle.nullDevice
    do {
        try process.run()
        process.waitUntilExit()
    } catch {
        return false
    }
    guard process.terminationStatus == 0 else { return false }
    if let window = observation.primaryWindow {
        _ = AXUIElementPerformAction(window, kAXRaiseAction as CFString)
    }
    let deadline = Date().addingTimeInterval(1)
    while Date() < deadline, !running.isActive {
        Thread.sleep(forTimeInterval: 0.02)
    }
    return running.isActive
}

private func exactSemanticText(_ element: AXUIElement, _ expected: String) -> Bool {
    return [
        stringAttribute(element, kAXTitleAttribute),
        stringAttribute(element, kAXDescriptionAttribute),
        stringAttribute(element, kAXValueAttribute),
    ].contains { $0.trimmingCharacters(in: .whitespacesAndNewlines) == expected }
}

private func centerY(_ value: Bounds) -> Double {
    return value.y + value.height / 2
}

private func mapOrderFields(
    side: String,
    textFields: [AXUIElement],
    labels: [String: [AXUIElement]]
) -> OrderFields? {
    guard textFields.count == 3 else { return nil }
    let priceLabel = side == "buy" ? "买入价格" : "卖出价格"
    let quantityLabel = side == "buy" ? "买入数量" : "卖出数量"
    let orderedLabels = ["证券代码", priceLabel, quantityLabel]
    let sortedFields = textFields.compactMap { field -> (AXUIElement, Bounds)? in
        guard let fieldBounds = bounds(of: field) else { return nil }
        return (field, fieldBounds)
    }.sorted { centerY($0.1) < centerY($1.1) }
    guard sortedFields.count == 3 else { return nil }
    if !orderedLabels.allSatisfy({ labels[$0]?.count == 1 }) {
        // Founder 6.12 exposes the three captions as one combined AXStaticText
        // while keeping exactly three vertically ordered editable controls.
        // The surface markers have already proven the side-specific captions;
        // require a strict, compact, same-column field geometry as fallback.
        let centers = sortedFields.map { centerY($0.1) }
        let xValues = sortedFields.map { $0.1.x }
        guard centers[1] - centers[0] >= 8,
              centers[2] - centers[1] >= 8,
              (xValues.max() ?? 0) - (xValues.min() ?? 0) <= 80 else {
            return nil
        }
        return OrderFields(
            code: sortedFields[0].0,
            price: sortedFields[1].0,
            quantity: sortedFields[2].0
        )
    }
    let labelBounds = orderedLabels.compactMap { name in
        labels[name].flatMap { bounds(of: $0[0]) }
    }
    let fieldBounds = textFields.compactMap { bounds(of: $0) }
    guard labelBounds.count == 3, fieldBounds.count == 3 else { return nil }

    let sortedLabels = zip(orderedLabels, labelBounds).sorted {
        centerY($0.1) < centerY($1.1)
    }
    let labelMappedFields = zip(textFields, fieldBounds).sorted {
        centerY($0.1) < centerY($1.1)
    }
    guard sortedLabels.map({ $0.0 }) == orderedLabels else { return nil }
    for index in 0..<3 {
        let label = sortedLabels[index].1
        let field = labelMappedFields[index].1
        let verticalTolerance = max(28.0, max(label.height, field.height) * 1.8)
        guard abs(centerY(label) - centerY(field)) <= verticalTolerance,
              field.x >= label.x,
              field.x - (label.x + label.width) <= 260 else {
            return nil
        }
    }
    return OrderFields(
        code: labelMappedFields[0].0,
        price: labelMappedFields[1].0,
        quantity: labelMappedFields[2].0
    )
}

private func supportsPress(_ element: AXUIElement) -> Bool {
    var raw: CFArray?
    guard AXUIElementCopyActionNames(element, &raw) == .success,
          let actions = raw as? [String] else {
        return false
    }
    return actions.contains(kAXPressAction as String)
}

private func focusedConfirmationDialogControls(
    _ observation: Observation,
    marker: (String) -> Bool
) -> TransactionDialogControls {
    guard let application = observation.applicationElement,
          let focusedWindow = elementAttribute(
            application,
            kAXFocusedWindowAttribute
          ) else {
        return TransactionDialogControls(
            markerPresent: false,
            confirmButtons: [],
            cancelButtons: [],
            renderedText: ""
        )
    }
    var markerPresent = false
    var confirmButtons: [AXUIElement] = []
    var cancelButtons: [AXUIElement] = []
    var textParts: [String] = []
    var visited = 0
    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= maximumDepth, visited < maximumNodes else { return }
        visited += 1
        let role = stringAttribute(element, kAXRoleAttribute)
        let values = [
            stringAttribute(element, kAXTitleAttribute),
            stringAttribute(element, kAXDescriptionAttribute),
            stringAttribute(element, kAXValueAttribute),
        ].filter { !$0.isEmpty }
        textParts.append(contentsOf: values)
        let text = values.joined(separator: " ")
        markerPresent = markerPresent || marker(text)
        if role == "AXButton" {
            if ["确定", "确认"].contains(
                stringAttribute(element, kAXTitleAttribute)
            ) {
                confirmButtons.append(element)
            }
            if stringAttribute(element, kAXTitleAttribute) == "取消" {
                cancelButtons.append(element)
            }
        }
        if Set(["AXOutline", "AXMenu", "AXMenuBar", "AXTable"]).contains(role) {
            return
        }
        let children = attribute(element, kAXChildrenAttribute)
            as? [AXUIElement] ?? []
        for child in children {
            walk(child, depth: depth + 1)
        }
    }
    walk(focusedWindow, depth: 0)
    return TransactionDialogControls(
        markerPresent: markerPresent,
        confirmButtons: confirmButtons,
        cancelButtons: cancelButtons,
        renderedText: textParts.joined(separator: " ")
    )
}

private func focusedTransactionDialogControls(
    _ observation: Observation
) -> TransactionDialogControls {
    return focusedConfirmationDialogControls(
        observation,
        marker: orderConfirmationMarker
    )
}

private func focusedCancelDialogControls(
    _ observation: Observation
) -> TransactionDialogControls {
    return focusedConfirmationDialogControls(
        observation,
        marker: cancelConfirmationMarker
    )
}

private func pressUniqueFocusedDialogButton(
    _ buttons: [AXUIElement]
) -> (pressed: Bool, mode: String) {
    guard buttons.count == 1 else { return (false, "none") }
    let button = buttons[0]
    if supportsPress(button) {
        return (
            AXUIElementPerformAction(
                button,
                kAXPressAction as CFString
            ) == .success,
            "semantic_focused_dialog_button"
        )
    }
    guard let buttonBounds = bounds(of: button) else {
        return (false, "none")
    }
    return (
        postSingleLeftClick(at: CGPoint(
            x: buttonBounds.x + buttonBounds.width / 2,
            y: buttonBounds.y + buttonBounds.height / 2
        )),
        "focused_dialog_button_coordinate"
    )
}

private func focusedBrokerResultDialogControls(
    _ observation: Observation,
    expectedKind: String
) -> BrokerResultDialogControls {
    guard let application = observation.applicationElement,
          let focusedWindow = elementAttribute(
            application,
            kAXFocusedWindowAttribute
          ) else {
        return BrokerResultDialogControls(
            kind: expectedKind,
            brokerOrderId: "",
            messageMatched: false,
            confirmButtons: []
        )
    }
    var textParts: [String] = []
    var confirmButtons: [AXUIElement] = []
    var visited = 0
    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= maximumDepth, visited < maximumNodes else { return }
        visited += 1
        let role = stringAttribute(element, kAXRoleAttribute)
        for value in [
            stringAttribute(element, kAXTitleAttribute),
            stringAttribute(element, kAXDescriptionAttribute),
            stringAttribute(element, kAXValueAttribute),
        ] where !value.isEmpty {
            textParts.append(value)
        }
        if role == "AXButton",
           ["确定", "确认"].contains(
            stringAttribute(element, kAXTitleAttribute)
           ) {
            confirmButtons.append(element)
        }
        if Set(["AXOutline", "AXMenu", "AXMenuBar", "AXTable"]).contains(role) {
            return
        }
        let children = attribute(element, kAXChildrenAttribute)
            as? [AXUIElement] ?? []
        for child in children {
            walk(child, depth: depth + 1)
        }
    }
    walk(focusedWindow, depth: 0)
    let rendered = textParts.joined(separator: " ")
    if expectedKind == "submit" {
        let pattern = #"委托已提交\s*[,，]?\s*合同号(?:是|为)?\s*(\d{1,32})"#
        let regex = try? NSRegularExpression(pattern: pattern)
        let range = NSRange(rendered.startIndex..<rendered.endIndex, in: rendered)
        let matches = regex?.matches(in: rendered, range: range) ?? []
        let orderIds = matches.compactMap { match -> String? in
            guard match.numberOfRanges == 2,
                  let valueRange = Range(match.range(at: 1), in: rendered) else {
                return nil
            }
            return String(rendered[valueRange])
        }
        let uniqueOrderIds = Array(Set(orderIds)).sorted()
        return BrokerResultDialogControls(
            kind: expectedKind,
            brokerOrderId: uniqueOrderIds.count == 1 ? uniqueOrderIds[0] : "",
            messageMatched: uniqueOrderIds.count == 1,
            confirmButtons: confirmButtons
        )
    }
    let matched = rendered.contains("撤单已提交")
    return BrokerResultDialogControls(
        kind: expectedKind,
        brokerOrderId: "",
        messageMatched: matched,
        confirmButtons: confirmButtons
    )
}

private func acknowledgeBrokerResult(
    expectedKind: String,
    command: String
) -> BrokerResultReadback {
    var latest = BrokerResultDialogControls(
        kind: expectedKind,
        brokerOrderId: "",
        messageMatched: false,
        confirmButtons: []
    )
    for attempt in 0..<3 {
        let observation = observe(command: command)
        latest = focusedBrokerResultDialogControls(
            observation,
            expectedKind: expectedKind
        )
        if latest.messageMatched { break }
        if attempt < 2 { usleep(80_000) }
    }
    guard latest.messageMatched else {
        return BrokerResultReadback(
            kind: expectedKind,
            status: "\(expectedKind)_result_unobserved",
            brokerOrderId: "",
            messageMatched: false,
            acknowledgmentPressed: false,
            acknowledgmentMode: "none",
            observedAt: isoTimestamp()
        )
    }
    let pressed = pressUniqueFocusedDialogButton(latest.confirmButtons)
    if pressed.pressed { usleep(80_000) }
    let acknowledgedStatus = expectedKind == "submit"
        ? "submit_result_acknowledged" : "cancel_result_acknowledged"
    let unprovenStatus = expectedKind == "submit"
        ? "submit_result_acknowledgment_unproven"
        : "cancel_result_acknowledgment_unproven"
    return BrokerResultReadback(
        kind: expectedKind,
        status: pressed.pressed
            ? acknowledgedStatus : unprovenStatus,
        brokerOrderId: latest.brokerOrderId,
        messageMatched: true,
        acknowledgmentPressed: pressed.pressed,
        acknowledgmentMode: pressed.mode,
        observedAt: isoTimestamp()
    )
}

private func guardedSubmitPoint(
    control: AXUIElement,
    window: Bounds?
) -> CGPoint? {
    guard let controlBounds = bounds(of: control),
          let window, window.width > 0, window.height > 0 else {
        return nil
    }
    let normalizedX = (controlBounds.x - window.x) / window.width
    let normalizedY = (controlBounds.y - window.y) / window.height
    let normalizedWidth = controlBounds.width / window.width
    let normalizedHeight = controlBounds.height / window.height
    guard (0.01...0.55).contains(normalizedX),
          (0.10...0.90).contains(normalizedY),
          (0.02...0.45).contains(normalizedWidth),
          (0.008...0.14).contains(normalizedHeight) else {
        return nil
    }
    return CGPoint(
        x: controlBounds.x + controlBounds.width / 2,
        y: controlBounds.y + controlBounds.height / 2
    )
}

private func isoTimestamp() -> String {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.string(from: Date())
}

private func unlockFailureDiagnostic(_ text: String) -> (String?, Int?) {
    let compact = text.replacingOccurrences(
        of: "\\s+", with: "", options: .regularExpression
    )
    let category: String?
    if ["账户已锁定", "账号已锁定", "密码已锁定"].contains(where: compact.contains) {
        category = "account_locked"
    } else if ["交易密码输入错误", "交易密码错误", "密码输入错误", "密码错误"]
        .contains(where: compact.contains) {
        category = "trade_password_incorrect"
    } else {
        category = nil
    }
    let pattern = "(?:剩余|还剩|还有|还可|还可以)[^0-9]{0,8}([0-9]{1,2})[^0-9]{0,4}次"
    let regex = try? NSRegularExpression(pattern: pattern)
    let range = NSRange(compact.startIndex..<compact.endIndex, in: compact)
    var remaining: Int?
    if let match = regex?.firstMatch(in: compact, range: range),
       let capture = Range(match.range(at: 1), in: compact) {
        remaining = Int(compact[capture])
    }
    if remaining == 0, category != nil {
        return ("attempt_budget_exhausted", 0)
    }
    return (category, remaining)
}

// A stale first-client-login sheet can belong to a separate window while
// ordinary trade is locked. Only the same account identifier
// may contribute a diagnostic; never mix another window's password controls.
private struct SecondaryClientLoginNotice {
    let window: AXUIElement
    let sheet: AXUIElement?
    let button: AXUIElement?
}

private func secondaryClientLoginNotices(_ windows: [AXUIElement], primary: AXUIElement,
                                       expected: String, allowClearedLogin: Bool = false) -> ([SecondaryClientLoginNotice], [String]) {
    guard validFingerprint(expected) else { return ([], []) }
    var matches: [SecondaryClientLoginNotice] = []
    var diagnostics: [String] = []
    for window in windows where !CFEqual(window, primary) {
        var texts = Set<String>()
        var accounts = Set<String>()
        var secureCount = 0
        var knownErrorSheet = false
        var matchedNotice: (AXUIElement, AXUIElement)? = nil
        var sheetCount = 0
        var scanned = 0
        var visited: [AXUIElement] = []
        var scanComplete = true
        func childElements(_ node: AXUIElement, _ name: String) -> [AXUIElement] {
            var value: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(node, name as CFString, &value)
            if error == .attributeUnsupported || error == .noValue { return [] }
            guard error == .success, let children = value as? [AXUIElement] else {
                scanComplete = false
                return []
            }
            return children
        }
        func diagnosticText(_ node: AXUIElement, _ name: String, allowNumericControlValue: Bool = false) -> String? {
            var value: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(node, name as CFString, &value)
            if error == .attributeUnsupported || error == .noValue { return nil }
            if error == .success, allowNumericControlValue, value is NSNumber { return nil }
            guard error == .success, let text = value as? String else {
                scanComplete = false
                return nil
            }
            return text.replacingOccurrences(of: #"\s+"#, with: "", options: .regularExpression)
        }
        func walk(_ node: AXUIElement, _ depth: Int) {
            if visited.contains(where: { CFEqual($0, node) }) { return }
            guard depth <= maximumDepth, scanned < maximumNodes else {
                scanComplete = false
                return
            }
            visited.append(node)
            scanned += 1
            guard let role = attribute(node, kAXRoleAttribute) as? String, !role.isEmpty else {
                scanComplete = false
                return
            }
            var rawSubrole: CFTypeRef?
            let subroleError = AXUIElementCopyAttributeValue(node, kAXSubroleAttribute as CFString, &rawSubrole)
            let absentSubrole = subroleError == .attributeUnsupported || subroleError == .noValue
            if !absentSubrole && (subroleError != .success || !(rawSubrole is String)) {
                scanComplete = false
                return
            }
            let secure = rawSubrole as? String == "AXSecureTextField"
            if secure { secureCount += 1 }
            if !secure && ["AXStaticText", "AXButton", "AXComboBox"].contains(role) {
                for key in [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute] {
                    if let text = diagnosticText(node, key,
                        allowNumericControlValue: role == "AXButton" && key == kAXValueAttribute) {
                        texts.insert(text)
                    }
                }
            }
            if !secure && ["AXComboBox", "AXTextField"].contains(role) {
                let value = diagnosticText(node, kAXValueAttribute) ?? ""
                if value.range(of: #"^\d{8,20}$"#, options: .regularExpression) != nil {
                    accounts.insert(maskedFingerprint(in: value))
                }
            }
            if role == "AXSheet" {
                sheetCount += 1
                let children = childElements(node, kAXChildrenAttribute)
                let bodies = children.filter { stringAttribute($0, kAXRoleAttribute) == "AXStaticText" }
                let buttons = children.filter { stringAttribute($0, kAXRoleAttribute) == "AXButton" }
                let textsByBody = bodies.map { body in
                    [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute].compactMap {
                        diagnosticText(body, $0)
                    }.filter { !$0.isEmpty }
                }
                let bodyTexts = textsByBody.flatMap { $0 }
                diagnostics.append("sheet_bodies=\(bodies.count):sheet_buttons=\(buttons.count):known_error_text=\(bodyTexts.contains(where: { $0.hasSuffix("用户名或密码错误") })):known_body_only=\(bodyTexts.allSatisfy { ["用户名或密码错误", "方正证券网上交易用户名或密码错误", "方正证券网上交易"].contains($0) }):button_id_match=\(buttons.count == 1 && stringAttribute(buttons[0], kAXIdentifierAttribute) == "action-button-1"):button_title_match=\(buttons.count == 1 && stringAttribute(buttons[0], kAXTitleAttribute) == "确定")")
                let knownSheet = (stringAttribute(node, kAXDescriptionAttribute) == "alert"
                    && (1...2).contains(bodies.count) && buttons.count == 1
                    && textsByBody.allSatisfy { !$0.isEmpty }
                    && bodyTexts.contains(where: { $0.hasSuffix("用户名或密码错误") })
                    && bodyTexts.allSatisfy { ["用户名或密码错误", "方正证券网上交易用户名或密码错误", "方正证券网上交易"].contains($0) }
                    && stringAttribute(buttons[0], kAXIdentifierAttribute) == "action-button-1"
                    && stringAttribute(buttons[0], kAXTitleAttribute) == "确定")
                if knownSheet { knownErrorSheet = true; matchedNotice = (node, buttons[0]) }
            }
            var children = childElements(node, kAXChildrenAttribute)
            for sheet in childElements(node, "AXSheets")
            where !children.contains(where: { CFEqual($0, sheet) }) {
                children.append(sheet)
            }
            for child in children {
                walk(child, depth + 1)
            }
        }
        walk(window, 0)
        for sheet in windows where stringAttribute(sheet, kAXRoleAttribute) == "AXSheet"
            && elementAttribute(sheet, kAXParentAttribute).map({ CFEqual($0, window) }) == true {
            walk(sheet, 0)
        }
        if secureCount > 0 {
            diagnostics.append("scan_complete=\(scanComplete):account_match=\(accounts == Set([expected])):account_count=\(accounts.count):secure=\(secureCount):sheets=\(sheetCount):known_error_sheet=\(knownErrorSheet):trade_account_mode=\(texts.contains("交易账户")):login_method=\(texts.contains("登录方式")):password_label=\(texts.contains("交易密码")):captcha_label=\(texts.contains("验证码")):login_button=\(texts.contains("登录"))")
        }
        guard scanComplete, secureCount == 1, accounts == Set([expected]),
              (sheetCount == 1 && knownErrorSheet) || (allowClearedLogin && sheetCount == 0),
              texts.contains("登录方式"),
              texts.contains("交易密码"), texts.contains("验证码"), texts.contains("登录") else { continue }
        if let matchedNotice {
            matches.append(SecondaryClientLoginNotice(window: window, sheet: matchedNotice.0, button: matchedNotice.1))
        } else if allowClearedLogin && sheetCount == 0 {
            matches.append(SecondaryClientLoginNotice(window: window, sheet: nil, button: nil))
        }
    }
    return (matches, diagnostics)
}

private func secondaryClientLoginError(_ windows: [AXUIElement], primary: AXUIElement,
                                       expected: String) -> (String?, [String]) {
    let result = secondaryClientLoginNotices(windows, primary: primary, expected: expected)
    return (result.0.count == 1 ? "trade_password_incorrect" : nil, result.1)
}

private func observe(command: String, auditTables: Bool = false) -> Observation {
    let started = DispatchTime.now()
    let trusted = AXIsProcessTrusted()
    guard let running = NSRunningApplication.runningApplications(
        withBundleIdentifier: bundleIdentifier
    ).first else {
        var receipt = emptyReceipt(
            command: command,
            status: "app_absent",
            reason: "Founder Securities process is not running"
        )
        receipt.timingMs = milliseconds(since: started)
        return Observation(
            receipt: receipt,
            runningApplication: nil,
            applicationElement: nil,
            primaryWindow: nil,
            secureFields: [],
            clientLoginCaptchaFields: [],
            confirmButtons: [],
            orderFields: nil,
            submitControls: []
        )
    }

    guard let screenLocked = screenLockState() else {
        var receipt = emptyReceipt(
            command: command,
            status: "screen_lock_state_unavailable",
            reason: "macOS login-session lock state could not be proven"
        )
        receipt.appRunning = true
        receipt.appActive = running.isActive
        receipt.appHidden = running.isHidden
        receipt.accessibilityTrusted = trusted
        receipt.windowBounds = primaryCoreGraphicsBounds(pid: running.processIdentifier)
        receipt.timingMs = milliseconds(since: started)
        return Observation(
            receipt: receipt,
            runningApplication: running,
            applicationElement: nil,
            primaryWindow: nil,
            secureFields: [],
            clientLoginCaptchaFields: [],
            confirmButtons: [],
            orderFields: nil,
            submitControls: []
        )
    }

    if screenLocked {
        var receipt = emptyReceipt(
            command: command,
            status: "screen_locked",
            reason: "macOS login session is locked"
        )
        receipt.appRunning = true
        receipt.appActive = running.isActive
        receipt.appHidden = running.isHidden
        receipt.screenLocked = true
        receipt.accessibilityTrusted = trusted
        receipt.windowBounds = primaryCoreGraphicsBounds(pid: running.processIdentifier)
        receipt.timingMs = milliseconds(since: started)
        return Observation(
            receipt: receipt,
            runningApplication: running,
            applicationElement: nil,
            primaryWindow: nil,
            secureFields: [],
            clientLoginCaptchaFields: [],
            confirmButtons: [],
            orderFields: nil,
            submitControls: []
        )
    }

    guard trusted else {
        var receipt = emptyReceipt(
            command: command,
            status: "accessibility_denied",
            reason: "helper has no existing Accessibility permission"
        )
        receipt.appRunning = true
        receipt.appActive = running.isActive
        receipt.appHidden = running.isHidden
        receipt.screenLocked = false
        receipt.windowBounds = primaryCoreGraphicsBounds(pid: running.processIdentifier)
        receipt.timingMs = milliseconds(since: started)
        return Observation(
            receipt: receipt,
            runningApplication: running,
            applicationElement: nil,
            primaryWindow: nil,
            secureFields: [],
            clientLoginCaptchaFields: [],
            confirmButtons: [],
            orderFields: nil,
            submitControls: []
        )
    }

    let application = AXUIElementCreateApplication(running.processIdentifier)
    AXUIElementSetMessagingTimeout(application, messagingTimeoutSeconds)
    var rawWindows: CFTypeRef?
    let windowError = AXUIElementCopyAttributeValue(
        application,
        kAXWindowsAttribute as CFString,
        &rawWindows
    )
    let windows = rawWindows as? [AXUIElement] ?? []
    let mainWindow = elementAttribute(application, kAXMainWindowAttribute)
    let focusedWindow = elementAttribute(application, kAXFocusedWindowAttribute)
    // Founder can leave a small "通达信键盘精灵" accessory window focused.
    // Scanning every AX window mixes its text field/table with the real
    // trading window and turns a proven query/cancel surface into
    // ``incomplete``. The CG/OCR path already binds to the largest layer-0
    // Founder window, so make AX use the same primary-window rule.
    let largestWindow = windows.max { left, right in
        let leftArea = bounds(of: left).map { $0.width * $0.height } ?? 0
        let rightArea = bounds(of: right).map { $0.width * $0.height } ?? 0
        return leftArea < rightArea
    }
    var primaryWindow = largestWindow ?? mainWindow ?? focusedWindow
    if command != "probe", let selected = primaryWindow,
       !normalizeFounderWindowForAction(selected) {
        primaryWindow = nil
    }
    let roots: [AXUIElement] = primaryWindow.map { [$0] } ?? []

    var nodeCount = 1
    var roleCounts: [String: Int] = ["AXApplication": 1]
    var markers = Set<String>()
    var secureFields: [AXUIElement] = []
    var ordinarySettableTextFields: [AXUIElement] = []
    var confirmButtons: [AXUIElement] = []
    var settableTextFieldCount = 0
    var tableShapes: [TableShape] = []
    var unlockDiagnosticText: [String] = []
    var tradeFingerprints: [String] = []
    var orderLabels: [String: [AXUIElement]] = [:]
    var buySubmitControls: [AXUIElement] = []
    var sellSubmitControls: [AXUIElement] = []
    let windowBounds = primaryCoreGraphicsBounds(pid: running.processIdentifier)

    func summarizeTable(_ table: AXUIElement) -> TableShape {
        let rows = attribute(table, kAXRowsAttribute) as? [AXUIElement] ?? []
        let columns = attribute(table, kAXColumnsAttribute) as? [AXUIElement] ?? []
        guard auditTables else {
            return TableShape(
                bounds: bounds(of: table),
                rowCount: rows.count,
                columnCount: columns.count,
                cellCount: nil,
                readableValueCount: nil,
                auditComplete: false,
                columns: nil,
                rowBounds: nil,
                tableAttributeNames: nil,
                rowAttributeNames: nil
            )
        }
        var rawTableAttributes: CFArray?
        let tableAttributes: [String]
        if AXUIElementCopyAttributeNames(table, &rawTableAttributes) == .success {
            tableAttributes = rawTableAttributes as? [String] ?? []
        } else {
            tableAttributes = []
        }
        var rawRowAttributes: CFArray?
        let rowAttributes: [String]
        if let firstRow = rows.first,
           AXUIElementCopyAttributeNames(firstRow, &rawRowAttributes) == .success {
            rowAttributes = rawRowAttributes as? [String] ?? []
        } else {
            rowAttributes = []
        }
        let columnSummaries = columns.map { column in
            TableColumn(
                title: [
                    stringAttribute(column, kAXTitleAttribute),
                    stringAttribute(column, kAXDescriptionAttribute),
                    stringAttribute(column, kAXValueAttribute),
                ].first(where: { !$0.isEmpty }) ?? "",
                bounds: bounds(of: column)
            )
        }
        var headerSummaries: [TableColumn] = []
        if let header = elementAttribute(table, kAXHeaderAttribute) {
            func walkHeader(_ element: AXUIElement, depth: Int) {
                guard depth <= 4 else { return }
                let role = stringAttribute(element, kAXRoleAttribute)
                let title = [
                    stringAttribute(element, kAXTitleAttribute),
                    stringAttribute(element, kAXDescriptionAttribute),
                    stringAttribute(element, kAXValueAttribute),
                ].first(where: { !$0.isEmpty }) ?? ""
                if ["AXButton", "AXSortButton"].contains(role), !title.isEmpty {
                    headerSummaries.append(
                        TableColumn(title: title, bounds: bounds(of: element))
                    )
                    return
                }
                let children = attribute(element, kAXChildrenAttribute)
                    as? [AXUIElement] ?? []
                for child in children {
                    walkHeader(child, depth: depth + 1)
                }
            }
            walkHeader(header, depth: 0)
        }
        var cellCount = 0
        var readableValueCount = 0
        for row in rows.prefix(100) {
            let cells = attribute(row, kAXChildrenAttribute) as? [AXUIElement] ?? []
            cellCount += cells.count
            for cell in cells {
                let values = [
                    stringAttribute(cell, kAXTitleAttribute),
                    stringAttribute(cell, kAXDescriptionAttribute),
                    stringAttribute(cell, kAXValueAttribute)
                ]
                if values.contains(where: { !$0.isEmpty }) {
                    readableValueCount += 1
                }
            }
        }
        return TableShape(
            bounds: bounds(of: table),
            rowCount: rows.count,
            columnCount: columns.count,
            cellCount: cellCount,
            readableValueCount: readableValueCount,
            auditComplete: rows.count <= 100,
            columns: headerSummaries.count == columns.count
                ? headerSummaries : columnSummaries,
            rowBounds: rows.prefix(100).compactMap { bounds(of: $0) },
            tableAttributeNames: tableAttributes.sorted(),
            rowAttributeNames: rowAttributes.sorted()
        )
    }

    func walk(_ element: AXUIElement, depth: Int) {
        guard depth <= maximumDepth, nodeCount < maximumNodes else { return }
        nodeCount += 1
        let role = stringAttribute(element, kAXRoleAttribute)
        let normalizedRole = role.isEmpty ? "unknown" : role
        roleCounts[normalizedRole, default: 0] += 1
        let subrole = stringAttribute(element, kAXSubroleAttribute)

        var structuralParts = [
            stringAttribute(element, kAXTitleAttribute),
            stringAttribute(element, kAXDescriptionAttribute),
            stringAttribute(element, kAXHelpAttribute),
            stringAttribute(element, kAXRoleDescriptionAttribute)
        ]
        let valueBearingRoles = Set(["AXStaticText", "AXButton", "AXRadioButton", "AXCheckBox"])
        if valueBearingRoles.contains(role) {
            structuralParts.append(stringAttribute(element, kAXValueAttribute))
        }
        let structuralText = structuralParts.joined(separator: " ")
        if ["AXStaticText", "AXButton"].contains(role), !structuralText.isEmpty {
            unlockDiagnosticText.append(structuralText)
        }
        for (needle, marker) in markerNeedles where structuralText.contains(needle) {
            markers.insert(marker)
        }
        for label in ["证券代码", "买入价格", "卖出价格", "买入数量", "卖出数量"]
        where exactSemanticText(element, label) {
            orderLabels[label, default: []].append(element)
        }
        if exactSemanticText(element, "买入下单") {
            buySubmitControls.append(element)
        }
        if exactSemanticText(element, "卖出下单") {
            sellSubmitControls.append(element)
        }

        if role == "AXTextField" {
            if isSettable(element, kAXValueAttribute) {
                settableTextFieldCount += 1
                if subrole != "AXSecureTextField" {
                    ordinarySettableTextFields.append(element)
                }
            }
            if subrole == "AXSecureTextField" {
                secureFields.append(element)
            }
        }
        if role == "AXButton",
           ["确定", "确认"].contains(
            stringAttribute(element, kAXTitleAttribute)
           ) {
            confirmButtons.append(element)
        }
        if role == "AXComboBox", let elementBounds = bounds(of: element),
           let windowBounds,
           elementBounds.x > windowBounds.x + windowBounds.width * 0.60 {
            let fingerprint = maskedFingerprint(
                in: stringAttribute(element, kAXValueAttribute)
            )
            if !fingerprint.isEmpty {
                tradeFingerprints.append(fingerprint)
            }
        }
        if role == "AXTable" {
            tableShapes.append(summarizeTable(element))
            return
        }
        if Set(["AXOutline", "AXMenu", "AXMenuBar"]).contains(role) {
            return
        }
        let children = attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []
        for child in children {
            walk(child, depth: depth + 1)
        }
    }

    for root in roots {
        walk(root, depth: 0)
    }

    // Keep modal diagnostics separate from the primary trading window. The
    // price/order controls must not be mixed with an alert, but a rejected
    // unlock must retain the broker's exact error class and attempt count.
    if secureFields.count == 1 {
        let primaryArea = primaryWindow.flatMap { bounds(of: $0) }
            .map { $0.width * $0.height } ?? 0
        for window in windows {
            guard let primaryWindow else { continue }
            // A separate login window can contain another account's error.
            // Only the target itself or an AX-attached sheet belongs to it.
            let parent = attribute(window, kAXParentAttribute)
            let sheets = attribute(primaryWindow, "AXSheets") as? [AXUIElement] ?? []
            guard CFEqual(window, primaryWindow)
                || parent.map({ CFEqual($0, primaryWindow) }) == true
                || sheets.contains(where: { CFEqual($0, window) }) else { continue }
            let box = bounds(of: window)
            let area = box.map { $0.width * $0.height } ?? 0
            let role = stringAttribute(window, kAXRoleAttribute)
            let subrole = stringAttribute(window, kAXSubroleAttribute)
            let description = stringAttribute(window, kAXDescriptionAttribute)
            guard role == "AXDialog" || subrole == "AXDialog"
                || description == "alert"
                || (primaryArea > 0 && area > 0 && area < primaryArea * 0.4)
            else { continue }
            var scanned = 0
            func collect(_ element: AXUIElement, depth: Int) {
                guard depth <= 5, scanned < 80 else { return }
                scanned += 1
                let role = stringAttribute(element, kAXRoleAttribute)
                if ["AXStaticText", "AXButton"].contains(role) {
                    unlockDiagnosticText.append([
                        stringAttribute(element, kAXTitleAttribute),
                        stringAttribute(element, kAXValueAttribute),
                        stringAttribute(element, kAXDescriptionAttribute),
                    ].joined(separator: " "))
                }
                for child in (attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []) {
                    collect(child, depth: depth + 1)
                }
            }
            collect(window, depth: 0)
        }
    }

    let hasBuy = markers.contains("buy_submit")
    let hasSell = markers.contains("sell_submit")
    let hasClientLogin = markers.contains("client_login_method")
        && markers.contains("trade_password_label")
        && markers.contains("captcha")
        && markers.contains("client_login_submit")
    let surfaceState: String
    let reason: String
    if hasClientLogin, secureFields.count == 1,
       ordinarySettableTextFields.count == 1 {
        surfaceState = "client_login_required"
        reason = "client login password and unique CAPTCHA field are present"
    } else if secureFields.count == 1, !hasBuy, !hasSell {
        surfaceState = "authentication_required"
        reason = "unique secure trade-password control is present"
    } else if (hasBuy != hasSell), settableTextFieldCount >= 3 {
        surfaceState = "trade_ready"
        reason = "unique semantic order surface and editable fields are present"
    } else if !tableShapes.isEmpty,
              tradeFingerprints.count == 1,
              secureFields.isEmpty,
              settableTextFieldCount == 0 {
        surfaceState = "query_only"
        reason = "account-bound query table is present without an order form"
    } else {
        surfaceState = "incomplete"
        reason = "required semantic controls are incomplete"
    }
    let side = hasBuy && !hasSell ? "buy" : hasSell && !hasBuy ? "sell" : "unknown"
    let orderFields = side == "unknown"
        ? nil
        : mapOrderFields(
            side: side,
            textFields: ordinarySettableTextFields,
            labels: orderLabels
        )
    let submitControls = side == "buy" ? buySubmitControls
        : side == "sell" ? sellSubmitControls : []
    let fingerprint = tradeFingerprints.count == 1 ? tradeFingerprints[0] : ""
    let canFocusUnlock = surfaceState == "authentication_required"
        && secureFields.count == 1
    let guardedConfirmAvailable = secureFields.count == 1
        && guardedUnlockConfirmPoint(
            field: bounds(of: secureFields[0]),
            window: windowBounds
        ) != nil
    let canKeychainUnlock = canFocusUnlock
        && (confirmButtons.count == 1 || guardedConfirmAvailable)
        && tradeFingerprints.count == 1
    let canFillClientLogin = surfaceState == "client_login_required"
        && secureFields.count == 1
        && ordinarySettableTextFields.count == 1
        && tradeFingerprints.count == 1
    let readablePositionValues = tableShapes.contains { table in
        table.auditComplete && (table.readableValueCount ?? 0) > 0
    }
    var unlockDiagnostic = unlockFailureDiagnostic(
        unlockDiagnosticText.joined(separator: " ")
    )
    var secondaryLoginDiagnostic: [String] = []
    if secureFields.count == 1, tradeFingerprints.count == 1, let primaryWindow {
        let secondary = secondaryClientLoginError(windows, primary: primaryWindow, expected: fingerprint)
        secondaryLoginDiagnostic = secondary.1
        if unlockDiagnostic.0 == nil, let category = secondary.0 {
            unlockDiagnostic = (category, unlockDiagnostic.1)
        }
    }
    let orderCapability = surfaceState == "trade_ready"
        && orderFields != nil
        && submitControls.count == 1
        && tradeFingerprints.count == 1
        && (
            supportsPress(submitControls[0])
            || guardedSubmitPoint(
                control: submitControls[0],
                window: windowBounds
            ) != nil
        )
    let capabilities = Capabilities(
        probe: true,
        focusUnlock: canFocusUnlock,
        keychainUnlockCandidate: canKeychainUnlock,
        focusClientLoginCaptcha: canFillClientLogin,
        keychainClientLoginFillCandidate: canFillClientLogin,
        prepare: orderCapability,
        submit: orderCapability,
        cancel: surfaceState == "query_only"
            && tableShapes.count == 1
            && tradeFingerprints.count == 1,
        readPositionValues: readablePositionValues,
        unattendedRecoveryProven: false
    )
    let receipt = Receipt(
        schemaVersion: schemaVersion,
        helperVersion: helperVersion,
        command: command,
        status: surfaceState,
        reason: reason,
        appRunning: true,
        appActive: running.isActive,
        appHidden: running.isHidden,
        screenLocked: false,
        accessibilityTrusted: true,
        windowCount: windows.count,
        mainWindowAvailable: mainWindow != nil,
        focusedWindowAvailable: focusedWindow != nil,
        windowReadError: windowError.rawValue,
        windowBounds: windowBounds,
        surfaceState: surfaceState,
        side: side,
        nodeCount: nodeCount,
        roleCounts: roleCounts,
        markers: markers.sorted(),
        secureFieldCount: secureFields.count,
        confirmButtonCount: confirmButtons.count,
        guardedConfirmAvailable: guardedConfirmAvailable,
        unlockFailureCategory: unlockDiagnostic.0,
        unlockRemainingAttempts: unlockDiagnostic.1,
        secureFieldClearedBeforeSet: nil,
        settableTextFieldCount: settableTextFieldCount,
        tableShapes: tableShapes,
        tradeAccountFingerprint: fingerprint,
        tradeAccountFingerprintCount: tradeFingerprints.count,
        capabilities: capabilities,
        action: nil,
        orderReadback: nil,
        queryReadback: nil,
        cancelReadback: nil,
        resultReadback: nil,
        timingMs: milliseconds(since: started)
    )
    var observation = Observation(
        receipt: receipt,
        runningApplication: running,
        applicationElement: application,
        primaryWindow: primaryWindow,
        secureFields: secureFields,
        clientLoginCaptchaFields: ordinarySettableTextFields,
        confirmButtons: confirmButtons,
        orderFields: orderFields,
        submitControls: submitControls
    )
    observation.receipt.unlockSurface = unlockSnapshot(observation, phase: "probe", started: started)
    observation.receipt.secondaryClientLoginDiagnostic = secondaryLoginDiagnostic.isEmpty ? nil : secondaryLoginDiagnostic
    return observation
}

private func emit(_ receipt: Receipt) {
    let encoder = JSONEncoder()
    encoder.keyEncodingStrategy = .convertToSnakeCase
    encoder.outputFormatting = [.sortedKeys]
    guard let data = try? encoder.encode(receipt) else {
        FileHandle.standardError.write(Data("receipt encoding failed\n".utf8))
        exit(70)
    }
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write(Data("\n".utf8))
}

private func option(_ name: String, in arguments: [String]) -> String {
    guard let index = arguments.firstIndex(of: name),
          arguments.indices.contains(index + 1) else {
        return ""
    }
    return arguments[index + 1]
}

private func validFingerprint(_ value: String) -> Bool {
    guard let regex = try? NSRegularExpression(pattern: #"^\d{3}\*{6}\d{3}$"#) else {
        return false
    }
    let range = NSRange(value.startIndex..<value.endIndex, in: value)
    return regex.firstMatch(in: value, range: range) != nil
}

private func readStandardInputSecret() -> String? {
    var data = FileHandle.standardInput.readDataToEndOfFile()
    defer {
        if !data.isEmpty {
            data.resetBytes(in: 0..<data.count)
        }
    }
    while let last = data.last, last == 10 || last == 13 {
        data.removeLast()
    }
    guard !data.isEmpty, data.count <= 128 else { return nil }
    return String(data: data, encoding: .utf8)
}

private struct OrderInput {
    let code: String
    let side: String
    let priceText: String
    let price: Decimal
    let quantity: Int
    let expectedFingerprint: String
}

private struct CancelInput {
    let order: OrderInput
    let orderId: String
}

private func parseOrderInput(_ arguments: [String]) -> OrderInput? {
    let code = option("--code", in: arguments)
    let side = option("--side", in: arguments).lowercased()
    let rawPrice = option("--price", in: arguments)
    let rawQuantity = option("--quantity", in: arguments)
    let fingerprint = option("--expected-fingerprint", in: arguments)
    guard code.range(of: #"^\d{6}$"#, options: .regularExpression) != nil,
          ["buy", "sell"].contains(side),
          rawPrice.range(
            of: #"^\d{1,6}(?:\.\d{1,3})?$"#,
            options: .regularExpression
          ) != nil,
          let price = Decimal(string: rawPrice, locale: Locale(identifier: "en_US_POSIX")),
          price > 0,
          let quantity = Int(rawQuantity),
          quantity > 0,
          quantity <= 10_000_000,
          validFingerprint(fingerprint) else {
        return nil
    }
    return OrderInput(
        code: code,
        side: side,
        priceText: NSDecimalNumber(decimal: price).stringValue,
        price: price,
        quantity: quantity,
        expectedFingerprint: fingerprint
    )
}

private func parseCancelInput(_ arguments: [String]) -> CancelInput? {
    let orderId = option("--order-id", in: arguments)
    guard let order = parseOrderInput(arguments),
          orderId.range(of: #"^\d{1,32}$"#, options: .regularExpression) != nil else {
        return nil
    }
    return CancelInput(order: order, orderId: orderId)
}

private func fieldString(_ element: AXUIElement) -> String {
    let raw = attribute(element, kAXValueAttribute)
    if let value = raw as? String { return value }
    if let value = raw as? NSNumber { return value.stringValue }
    return ""
}

private func normalizedCode(_ value: String) -> String {
    guard let regex = try? NSRegularExpression(pattern: #"(?<!\d)\d{6}(?!\d)"#) else {
        return ""
    }
    let range = NSRange(value.startIndex..<value.endIndex, in: value)
    let matches = regex.matches(in: value, range: range)
    guard matches.count == 1,
          let swiftRange = Range(matches[0].range, in: value) else {
        return ""
    }
    return String(value[swiftRange])
}

private func normalizedDecimal(_ value: String) -> Decimal? {
    let cleaned = value
        .replacingOccurrences(of: "¥", with: "")
        .replacingOccurrences(of: "￥", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    // Decimal(string:) accepts a numeric prefix followed by arbitrary text.
    // Order fields and confirmation tokens must prove the entire value.
    guard cleaned.range(
        of: #"^[+-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?$"#,
        options: .regularExpression
    ) != nil else { return nil }
    return Decimal(string: cleaned.replacingOccurrences(of: ",", with: ""), locale: Locale(identifier: "en_US_POSIX"))
}

private func normalizedQuantity(_ value: String) -> Int? {
    let cleaned = value
        .replacingOccurrences(of: ",", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    return Int(cleaned)
}

private func currentOrderReadback(
    input: OrderInput,
    fields: OrderFields,
    submitControlCount: Int,
    submitted: Bool = false,
    saved: Bool = false,
    started: Bool = false,
    formCleared: Bool? = nil,
    clickMode: String = "none"
) -> OrderReadback {
    let code = normalizedCode(fieldString(fields.code))
    let price = normalizedDecimal(fieldString(fields.price))
    let quantity = normalizedQuantity(fieldString(fields.quantity))
    return OrderReadback(
        code: code,
        side: input.side,
        price: price.map { NSDecimalNumber(decimal: $0).stringValue } ?? "",
        quantity: quantity,
        fieldMappingProven: true,
        submitControlCount: submitControlCount,
        submitted: submitted,
        saved: saved,
        started: started,
        formCleared: formCleared,
        clickMode: clickMode,
        observedAt: isoTimestamp()
    )
}

private func orderReadbackMatches(_ readback: OrderReadback, _ input: OrderInput) -> Bool {
    guard readback.code == input.code,
          readback.side == input.side,
          readback.quantity == input.quantity,
          let price = Decimal(
            string: readback.price,
            locale: Locale(identifier: "en_US_POSIX")
          ) else {
        return false
    }
    return price == input.price
}

private func ocrOrderMatches(_ tokens: [OCRToken], _ input: OrderInput) -> Bool {
    let sideText = input.side == "buy" ? "买入" : "卖出"
    let codeMatches = tokens.filter {
        normalizedCode($0.text) == input.code
    }.count
    let priceMatches = tokens.filter {
        normalizedDecimal($0.text) == input.price
    }.count
    let quantityMatches = tokens.filter {
        normalizedQuantity($0.text) == input.quantity
    }.count
    let sideMatches = tokens.filter { $0.text.contains(sideText) }.count
    return codeMatches >= 1
        && priceMatches >= 1
        && quantityMatches >= 1
        && sideMatches >= 1
}

private func confirmationOrderTextMatches(
    _ rendered: String,
    _ input: OrderInput
) -> Bool {
    let sideText = input.side == "buy" ? "买入" : "卖出"
    guard rendered.contains(sideText) else { return false }
    let escapedCode = NSRegularExpression.escapedPattern(for: input.code)
    guard rendered.range(
        of: "(?<![0-9])\(escapedCode)(?![0-9])",
        options: .regularExpression
    ) != nil else { return false }
    guard let regex = try? NSRegularExpression(
        pattern: #"(?<![0-9])[0-9]+(?:[.,][0-9]+)?(?![0-9])"#
    ) else { return false }
    let range = NSRange(rendered.startIndex..<rendered.endIndex, in: rendered)
    let values = regex.matches(in: rendered, range: range).compactMap {
        Range($0.range, in: rendered).map { String(rendered[$0]) }
    }
    return values.contains { normalizedDecimal($0) == input.price }
        && values.contains { normalizedQuantity($0) == input.quantity }
}

private func orderConfirmationMarker(_ rendered: String) -> Bool {
    return rendered.contains("交易确认")
        || rendered.contains("委托确认")
        || rendered.contains("确认委托")
}

private func cancelConfirmationMarker(_ rendered: String) -> Bool {
    return rendered.contains("确认撤单")
        || rendered.contains("撤单确认")
        || rendered.contains("是否撤")
        || rendered.contains("撤销委托")
}

private func normalizedBrokerSide(_ value: String) -> String {
    let text = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    if ["买入", "买", "buy", "b"].contains(text) { return "buy" }
    if ["卖出", "卖", "sell", "s"].contains(text) { return "sell" }
    return ""
}

private func cancelNumericTupleMatches(
    _ row: [String: String],
    input: CancelInput
) -> Bool {
    return row["委托编号"]?.trimmingCharacters(in: .whitespacesAndNewlines)
            == input.orderId
        && normalizedCode(row["证券代码"] ?? "") == input.order.code
        && normalizedDecimal(row["委托价格"] ?? "") == input.order.price
        && normalizedQuantity(row["委托数量"] ?? "") == input.order.quantity
}

private func cancelRowMatches(_ row: [String: String], input: CancelInput) -> Bool {
    return cancelNumericTupleMatches(row, input: input)
        && normalizedBrokerSide(row["买卖标志"] ?? "") == input.order.side
}

private func boundedCancelSide(_ value: String) -> String {
    let exact = normalizedBrokerSide(value)
    if !exact.isEmpty { return exact }
    let compact = value
        .replacingOccurrences(of: " ", with: "")
        .trimmingCharacters(in: .whitespacesAndNewlines)
    guard compact.count == 2 else { return "" }
    if compact.hasSuffix("入") { return "buy" }
    if compact.hasSuffix("出") { return "sell" }
    return ""
}

private func cancelRowMatchesWithBoundedSide(
    _ row: [String: String],
    input: CancelInput
) -> Bool {
    return cancelNumericTupleMatches(row, input: input)
        && boundedCancelSide(row["买卖标志"] ?? "") == input.order.side
}

private func cancelRowProofMode(
    query: QueryReadback, tokens: [OCRToken], shape: TableShape,
    targetIndex: Int, input: CancelInput
) -> String? {
    guard shape.auditComplete,
          let rowBounds = shape.rowBounds, let columns = shape.columns,
          query.rows.count == rowBounds.count,
          query.rows.indices.contains(targetIndex),
          cancelRowMatchesWithBoundedSide(query.rows[targetIndex], input: input) else { return nil }
    let row = rowBounds[targetIndex]
    let identityHeaders: Set<String> = ["证券代码", "委托编号", "委托价格", "委托数量", "买卖标志"]
    var seen = Set<String>()
    var boundedSide = false
    for column in columns where identityHeaders.contains(normalizedHeader(column.title)) {
        let title = normalizedHeader(column.title)
        guard seen.insert(title).inserted, let bounds = column.bounds else { return nil }
        let cells = tokens.filter {
            let x = $0.bounds.x + $0.bounds.width / 2
            let y = $0.bounds.y + $0.bounds.height / 2
            return x >= bounds.x - 2 && x <= bounds.x + bounds.width + 2
                && y >= row.y - 2 && y <= row.y + row.height + 2
        }
        guard !cells.isEmpty else { return nil }
        let confident = cells.allSatisfy { $0.confidence >= minimumCriticalOCRConfidence }
        if title == "买卖标志" {
            boundedSide = !confident || normalizedBrokerSide(query.rows[targetIndex][title] ?? "").isEmpty
        } else if !confident { return nil }
    }
    guard seen == identityHeaders else { return nil }
    return boundedSide ? "exact_numeric_tuple_bounded_side_suffix" : "exact_order_tuple"
}

private func actionStripTokens(
    _ tokens: [OCRToken],
    label: String,
    window: Bounds
) -> [OCRToken] {
    return tokens.filter { token in
        let centerX = token.bounds.x + token.bounds.width / 2
        let centerY = token.bounds.y + token.bounds.height / 2
        let normalizedX = (centerX - window.x) / window.width
        let normalizedY = (centerY - window.y) / window.height
        return token.text.trimmingCharacters(in: .whitespacesAndNewlines) == label
            && token.confidence >= 0.25
            && (0.0...0.25).contains(normalizedX)
            && (0.015...0.12).contains(normalizedY)
    }
}

private func imagePatchBytes(
    image: CGImage,
    screenBounds: Bounds,
    center: CGPoint,
    radius: Double = 9
) -> [UInt8]? {
    guard screenBounds.width > 0, screenBounds.height > 0 else { return nil }
    let scaleX = Double(image.width) / screenBounds.width
    let scaleY = Double(image.height) / screenBounds.height
    let rect = CGRect(
        x: max(0, (Double(center.x) - screenBounds.x - radius) * scaleX),
        y: max(0, (Double(center.y) - screenBounds.y - radius) * scaleY),
        width: min(Double(image.width), radius * 2 * scaleX),
        height: min(Double(image.height), radius * 2 * scaleY)
    ).integral
    guard rect.width >= 2, rect.height >= 2,
          let crop = image.cropping(to: rect) else { return nil }
    let width = 24
    let height = 24
    var bytes = [UInt8](repeating: 0, count: width * height * 4)
    guard let context = CGContext(
        data: &bytes,
        width: width,
        height: height,
        bitsPerComponent: 8,
        bytesPerRow: width * 4,
        space: CGColorSpaceCreateDeviceRGB(),
        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue
    ) else { return nil }
    context.interpolationQuality = .none
    context.draw(crop, in: CGRect(x: 0, y: 0, width: width, height: height))
    return bytes
}

private func imagePatchDifference(_ left: [UInt8], _ right: [UInt8]) -> Double? {
    guard left.count == right.count, !left.isEmpty else { return nil }
    let total = zip(left, right).reduce(0.0) { partial, pair in
        partial + abs(Double(pair.0) - Double(pair.1))
    }
    return total / Double(left.count) / 255.0
}

private func cancelSelectionProven(
    before: CGImage,
    after: CGImage,
    screenBounds: Bounds,
    tableBounds: Bounds,
    rowBounds: [Bounds],
    targetIndex: Int
) -> Bool {
    guard rowBounds.indices.contains(targetIndex) else { return false }
    var differences: [Double] = []
    for row in rowBounds {
        let point = CGPoint(
            x: tableBounds.x + 9,
            y: row.y + row.height / 2
        )
        guard let first = imagePatchBytes(
            image: before,
            screenBounds: screenBounds,
            center: point
        ), let second = imagePatchBytes(
            image: after,
            screenBounds: screenBounds,
            center: point
        ), let difference = imagePatchDifference(first, second) else {
            return false
        }
        differences.append(difference)
    }
    let target = differences[targetIndex]
    let others = differences.enumerated()
        .filter { $0.offset != targetIndex }
        .map(\.element)
    return target >= 0.015
        && (others.max() ?? 0) <= max(0.012, target * 0.45)
}

private func validateOrderSurface(
    _ observation: Observation,
    input: OrderInput
) -> String? {
    let receipt = observation.receipt
    guard receipt.surfaceState == "trade_ready",
          receipt.side == input.side,
          receipt.capabilities.prepare,
          receipt.capabilities.submit,
          observation.orderFields != nil,
          observation.submitControls.count == 1 else {
        return "native order surface, fields, side, or submit control were not uniquely proven"
    }
    guard receipt.tradeAccountFingerprintCount == 1,
          receipt.tradeAccountFingerprint == input.expectedFingerprint else {
        return "unique page and caller trade-account fingerprints did not match"
    }
    return nil
}

private func setOrderFields(_ fields: OrderFields, input: OrderInput) -> Bool {
    guard AXUIElementSetAttributeValue(
        fields.code,
        kAXFocusedAttribute as CFString,
        kCFBooleanTrue
    ) == .success else { return false }
    let codeResult = AXUIElementSetAttributeValue(
        fields.code,
        kAXValueAttribute as CFString,
        input.code as CFTypeRef
    )
    guard codeResult == .success else { return false }
    // Founder keeps an internal security selection separate from the visible
    // field value. Moving focus away commits the security before the dependent
    // price and quantity fields are populated.
    usleep(80_000)
    guard AXUIElementSetAttributeValue(
        fields.price,
        kAXFocusedAttribute as CFString,
        kCFBooleanTrue
    ) == .success else { return false }
    usleep(120_000)
    let priceResult = AXUIElementSetAttributeValue(
        fields.price,
        kAXValueAttribute as CFString,
        input.priceText as CFTypeRef
    )
    let quantityResult = AXUIElementSetAttributeValue(
        fields.quantity,
        kAXValueAttribute as CFString,
        String(input.quantity) as CFTypeRef
    )
    usleep(20_000)
    return priceResult == .success && quantityResult == .success
}

private func clearOrderFields(
    _ fields: OrderFields,
    record: ([String: String]) -> Void = { _ in }
) -> Bool {
    let deadline = Date().addingTimeInterval(3)
    func read(_ field: AXUIElement) -> String? {
        guard Date() < deadline else { return nil }
        let raw = attribute(field, kAXValueAttribute)
        if let value = raw as? String { return value.trimmingCharacters(in: .whitespacesAndNewlines) }
        if let value = raw as? NSNumber { return value.stringValue }
        return nil // Unreadable or locked is not an empty field.
    }
    func zeroOrEmpty(_ value: String?) -> Bool {
        guard let value else { return false }
        return value.isEmpty || value.range(of: #"^[+-]?0+(\.0+)?$"#, options: .regularExpression) != nil
    }
    // Clear the security once: repeating this write retriggers quote callbacks.
    let codeResult = AXUIElementSetAttributeValue(
        fields.code, kAXValueAttribute as CFString, "" as CFTypeRef
    )
    if codeResult != .success {
        record(["phase": "code_clear", "writes_succeeded": "false", "click_mode": "none"])
        return false
    }
    usleep(100_000)
    var shouldClear = true
    var quietSamples = 0
    // Programmed waits total 400–900 ms, with a 3 s polling budget including
    // AX calls. Quiet samples contain no new field writes.
    for attempt in 1...8 {
        guard Date() < deadline else { return false }
        var writesSucceeded = true
        if shouldClear {
            writesSucceeded = [fields.quantity, fields.price].map { field -> AXError in
                guard Date() < deadline else { return .cannotComplete }
                return AXUIElementSetAttributeValue(field, kAXValueAttribute as CFString, "" as CFTypeRef)
            }.allSatisfy({ $0 == .success })
        }
        usleep(100_000)
        let code = read(fields.code)
        let price = read(fields.price)
        let quantity = read(fields.quantity)
        let readable = code != nil && price != nil && quantity != nil
        let neutral = Date() < deadline && writesSucceeded && code == "" && zeroOrEmpty(price) && zeroOrEmpty(quantity)
        quietSamples = neutral ? quietSamples + 1 : 0
        record([
            "attempt": String(attempt), "code": code ?? "<unreadable>",
            "price": price ?? "<unreadable>", "quantity": quantity ?? "<unreadable>",
            "reads_proven": String(readable), "writes_succeeded": String(writesSucceeded),
            "quiet_samples": String(quietSamples),
            "sequence": "code_once_then_dependent_fields", "click_mode": "none"
        ])
        if quietSamples >= 3 { return true }
        shouldClear = !neutral
    }
    return false
}

private func prepareOrder(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    var initial = observe(command: "prepare-order")
    var receipt = initial.receipt
    guard arguments.contains("--allow-order-prepare"),
          let input = parseOrderInput(arguments) else {
        receipt.status = "prepare_arguments_invalid"
        receipt.reason = "bounded code, side, price, quantity, fingerprint and explicit prepare flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let dialogs = checkDialogs(arguments: arguments)
    guard dialogs.status == "dialogs_clear" else {
        receipt.status = "prepare_dialogs_unproven"
        receipt.reason = dialogs.reason
        return receipt
    }
    initial = observe(command: "prepare-order")
    receipt = initial.receipt
    if let reason = validateOrderSurface(initial, input: input) {
        receipt.status = "prepare_surface_unproven"
        receipt.reason = reason
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard let fields = initial.orderFields,
          activateFounder(initial),
          setOrderFields(fields, input: input) else {
        receipt.status = "prepare_field_set_failed"
        receipt.reason = "one or more order fields could not be set"
        receipt.action = ActionResult(
            attempted: true,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    var readback = currentOrderReadback(
        input: input,
        fields: fields,
        submitControlCount: initial.submitControls.count
    )
    guard orderReadbackMatches(readback, input) else {
        _ = clearOrderFields(fields)
        receipt.status = "prepare_readback_mismatch"
        receipt.reason = "exact code, side, price and quantity readback did not match"
        receipt.orderReadback = readback
        receipt.action = ActionResult(
            attempted: true,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let clearAfter = arguments.contains("--clear-after-readback")
    if clearAfter {
        var clearEvidence: [[String: String]] = []
        let cleared = clearOrderFields(fields) { clearEvidence.append($0) }
        readback = OrderReadback(
            code: readback.code,
            side: readback.side,
            price: readback.price,
            quantity: readback.quantity,
            fieldMappingProven: readback.fieldMappingProven,
            submitControlCount: readback.submitControlCount,
            submitted: false,
            saved: false,
            started: false,
            formCleared: cleared,
            clickMode: "none",
            observedAt: readback.observedAt
        )
        readback.clearEvidence = clearEvidence
        guard cleared else {
            receipt.status = "prepare_clear_unproven"
            receipt.reason = "prepared fields were read back but could not be proven cleared"
            receipt.orderReadback = readback
            receipt.timingMs = milliseconds(since: started)
            return receipt
        }
    }
    receipt.status = "prepared"
    receipt.reason = clearAfter
        ? "exact order fields read back and cleared without submit"
        : "exact order fields read back and left prepared without submit"
    receipt.orderReadback = readback
    receipt.action = ActionResult(
        attempted: true,
        succeeded: true,
        requiresUserInput: false,
        confirmPressed: false,
        confirmationMode: "none",
        unlockPathProven: false
    )
    receipt.timingMs = milliseconds(since: started)
    return receipt
}

private func submitPreparedOrder(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    let initial = observe(command: "submit-prepared-order")
    var receipt = initial.receipt
    guard arguments.contains("--allow-single-submit"),
          let input = parseOrderInput(arguments) else {
        receipt.status = "submit_arguments_invalid"
        receipt.reason = "bounded code, side, price, quantity, fingerprint and explicit single-submit flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    if let reason = validateOrderSurface(initial, input: input) {
        receipt.status = "submit_surface_unproven"
        receipt.reason = reason
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard let fields = initial.orderFields else {
        receipt.status = "submit_field_mapping_unproven"
        receipt.reason = "order fields were not uniquely mapped"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    var readback = currentOrderReadback(
        input: input,
        fields: fields,
        submitControlCount: initial.submitControls.count
    )
    guard orderReadbackMatches(readback, input) else {
        receipt.status = "submit_readback_mismatch"
        receipt.reason = "prepared order changed before the final click"
        receipt.orderReadback = readback
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard activateFounder(initial) else {
        receipt.status = "app_activation_failed"
        receipt.reason = "Founder window could not be proven frontmost"
        receipt.orderReadback = readback
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    readback = currentOrderReadback(
        input: input,
        fields: fields,
        submitControlCount: initial.submitControls.count
    )
    guard orderReadbackMatches(readback, input) else {
        receipt.status = "submit_readback_changed_after_activation"
        receipt.reason = "prepared order changed after app activation"
        receipt.orderReadback = readback
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    let clickMode = "quantity_field_single_return"
    let focusQuantity = AXUIElementSetAttributeValue(
        fields.quantity,
        kAXFocusedAttribute as CFString,
        kCFBooleanTrue
    ) == .success
    let clickSucceeded = focusQuantity && postSingleReturnKey()
    guard clickSucceeded else {
        readback = OrderReadback(
            code: readback.code,
            side: readback.side,
            price: readback.price,
            quantity: readback.quantity,
            fieldMappingProven: readback.fieldMappingProven,
            submitControlCount: readback.submitControlCount,
            submitted: false,
            saved: false,
            started: false,
            formCleared: nil,
            clickMode: clickMode,
            observedAt: isoTimestamp()
        )
        receipt.status = "submit_click_failed"
        receipt.reason = "the unique submit control could not be pressed"
        receipt.orderReadback = readback
        receipt.action = ActionResult(
            attempted: true,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: clickMode,
            unlockPathProven: false
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    usleep(180_000)
    let postClick = observe(command: "submit-prepared-order")
    let focusedDialog = focusedTransactionDialogControls(postClick)
    let confirmationCandidate = !focusedDialog.confirmButtons.isEmpty
        || postClick.receipt.windowCount > receipt.windowCount
        || postClick.receipt.markers.contains("order_confirmation")
    let confirmationMarker = focusedDialog.markerPresent
        || postClick.receipt.markers.contains("order_confirmation")
    let confirmationOrderMatched = focusedDialog.markerPresent
        && confirmationOrderTextMatches(focusedDialog.renderedText, input)
    if confirmationCandidate,
       confirmationMarker,
       !confirmationOrderMatched,
       focusedDialog.cancelButtons.count == 1 {
        let cancelled = pressUniqueFocusedDialogButton(
            focusedDialog.cancelButtons
        )
        if cancelled.pressed {
            usleep(120_000)
            let afterCancel = focusedTransactionDialogControls(
                observe(command: "submit-prepared-order")
            )
            if !afterCancel.markerPresent {
                readback = OrderReadback(
                    code: readback.code,
                    side: readback.side,
                    price: readback.price,
                    quantity: readback.quantity,
                    fieldMappingProven: readback.fieldMappingProven,
                    submitControlCount: readback.submitControlCount,
                    submitted: false,
                    saved: false,
                    started: true,
                    formCleared: nil,
                    clickMode: "confirmation_identity_mismatch_cancelled",
                    observedAt: isoTimestamp()
                )
                receipt.status = "submit_confirmation_identity_mismatch_cancelled"
                receipt.reason = "focused confirmation tuple did not match; confirmation was cancelled without broker submit"
                receipt.orderReadback = readback
                receipt.action = ActionResult(
                    attempted: true,
                    succeeded: false,
                    requiresUserInput: false,
                    confirmPressed: false,
                    confirmationMode: "confirmation_identity_mismatch_cancelled",
                    unlockPathProven: false
                )
                receipt.timingMs = milliseconds(since: started)
                return receipt
            }
        }
    }
    var brokerConfirmationPressed = false
    var brokerConfirmationMode = "none"
    var brokerResult: BrokerResultReadback?
    if confirmationCandidate,
       confirmationMarker,
       confirmationOrderMatched {
        let pressed = pressUniqueFocusedDialogButton(
            focusedDialog.confirmButtons
        )
        brokerConfirmationPressed = pressed.pressed
        brokerConfirmationMode = pressed.mode
        if brokerConfirmationPressed {
            usleep(120_000)
            brokerResult = acknowledgeBrokerResult(
                expectedKind: "submit",
                command: "submit-prepared-order"
            )
        }
    }
    let confirmationUnproven = !brokerConfirmationPressed
    let submitted = brokerConfirmationPressed
    readback = OrderReadback(
        code: readback.code,
        side: readback.side,
        price: readback.price,
        quantity: readback.quantity,
        fieldMappingProven: readback.fieldMappingProven,
        submitControlCount: readback.submitControlCount,
        submitted: submitted,
        saved: brokerConfirmationPressed,
        started: true,
        formCleared: nil,
        clickMode: brokerConfirmationPressed
            ? "\(clickMode)+\(brokerConfirmationMode)" : clickMode,
        observedAt: isoTimestamp()
    )
    receipt.status = confirmationUnproven
        ? "submit_confirmation_unproven" : "submit_confirmed"
    receipt.reason = confirmationUnproven
        ? "initial submit was pressed but broker confirmation could not be proven exactly"
        : "exact prepared order received one submit action and one exact broker confirmation"
    receipt.orderReadback = readback
    receipt.resultReadback = brokerResult
    receipt.action = ActionResult(
        attempted: true,
        succeeded: submitted,
        requiresUserInput: false,
        confirmPressed: brokerConfirmationPressed,
        confirmationMode: brokerConfirmationPressed
            ? brokerConfirmationMode : clickMode,
        unlockPathProven: false
    )
    receipt.timingMs = milliseconds(since: started)
    return receipt
}

private func pendingClosedServerRejection(arguments: [String], acknowledge: Bool) -> Receipt {
    let observation = observe(command: "probe-submit-rejection")
    var receipt = observation.receipt
    receipt.status = "submit_rejection_unproven"
    guard let input = parseOrderInput(arguments),
          receipt.tradeAccountFingerprint == input.expectedFingerprint,
          receipt.tradeAccountFingerprintCount == 1,
          let fields = observation.orderFields,
          let app = observation.applicationElement else { return receipt }
    let readback = currentOrderReadback(input: input, fields: fields,
        submitControlCount: observation.submitControls.count,
        submitted: false, saved: false, started: false, clickMode: "rejection_probe")
    guard orderReadbackMatches(readback, input) else { return receipt }
    let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
    var matches: [[AXUIElement]] = []
    for window in windows {
        var texts: [String] = []
        var buttons: [AXUIElement] = []
        var visited = 0
        func walk(_ el: AXUIElement, depth: Int) {
            guard depth <= maximumDepth, visited < maximumNodes else { return }
            visited += 1
            let role = stringAttribute(el, kAXRoleAttribute)
            if ["AXTable", "AXMenu", "AXMenuBar"].contains(role) { return }
            for key in [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute] {
                let value = stringAttribute(el, key as String)
                if !value.isEmpty { texts.append(value) }
            }
            if role == "AXButton", exactSemanticText(el, "确定") { buttons.append(el) }
            for child in attribute(el, kAXChildrenAttribute) as? [AXUIElement] ?? [] { walk(child, depth: depth + 1) }
        }
        walk(window, depth: 0)
        let text = texts.joined(separator: " ")
        if text.contains("委托已提交,证券系统返回的原因:")
            && text.contains("该功能禁止在目前系统状态下运行")
            && text.contains("4-关闭状态") && text.contains("3-就绪状态")
            && !text.contains("合同号") && buttons.count == 1 { matches.append(buttons) }
    }
    guard matches.count == 1 else { return receipt }
    receipt.orderReadback = readback
    receipt.reason = "exact prepared tuple and unique server-closed rejection alert proven"
    var pressed = false
    var mode = "none"
    if acknowledge {
        let action = pressUniqueFocusedDialogButton(matches[0])
        pressed = action.pressed
        mode = action.mode
    }
    receipt.status = acknowledge
        ? (pressed ? "submit_rejection_acknowledged" : "submit_rejection_ack_unproven")
        : "submit_rejection_proven"
    receipt.resultReadback = BrokerResultReadback(kind: "submit", status: "server_closed_rejection",
        brokerOrderId: "", messageMatched: true, acknowledgmentPressed: pressed,
        acknowledgmentMode: mode, observedAt: isoTimestamp())
    return receipt
}

private func pendingOrderConfirmation(
    arguments: [String],
    pressConfirmation: Bool
) -> Receipt {
    let started = DispatchTime.now()
    let command = pressConfirmation
        ? "confirm-pending-order" : "probe-pending-order-confirmation"
    var observation = observe(command: command)
    var receipt = observation.receipt
    guard let input = parseOrderInput(arguments) else {
        receipt.status = "order_confirmation_arguments_invalid"
        receipt.reason = "exact order tuple and masked account are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    if pressConfirmation {
        guard arguments.contains("--allow-single-order-confirmation") else {
            receipt.status = "order_confirmation_not_explicitly_enabled"
            receipt.reason = "--allow-single-order-confirmation is required"
            receipt.timingMs = milliseconds(since: started)
            return receipt
        }
        guard activateFounder(observation) else {
            receipt.status = "app_activation_failed"
            receipt.reason = "Founder window could not be proven frontmost"
            receipt.timingMs = milliseconds(since: started)
            return receipt
        }
        observation = observe(command: command)
        receipt = observation.receipt
    }
    guard receipt.tradeAccountFingerprint == input.expectedFingerprint,
          receipt.tradeAccountFingerprintCount == 1 else {
        receipt.status = "trade_account_binding_unproven"
        receipt.reason = "unique page and caller trade-account fingerprints did not match"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let focusedDialog = focusedTransactionDialogControls(observation)
    guard focusedDialog.markerPresent,
          focusedDialog.confirmButtons.count == 1,
          let fields = observation.orderFields else {
        receipt.status = "order_confirmation_surface_unproven"
        receipt.reason = "a unique native transaction confirmation was not proven"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    var readback = currentOrderReadback(
        input: input,
        fields: fields,
        submitControlCount: observation.submitControls.count,
        submitted: false,
        saved: false,
        started: true,
        clickMode: "pending_confirmation"
    )
    guard orderReadbackMatches(readback, input),
          confirmationOrderTextMatches(focusedDialog.renderedText, input) else {
        receipt.status = "order_confirmation_tuple_mismatch"
        receipt.reason = "visible confirmation did not retain the exact prepared order tuple"
        receipt.orderReadback = readback
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard pressConfirmation else {
        receipt.status = "order_confirmation_ready"
        receipt.reason = "unique native transaction confirmation and exact order tuple are proven"
        receipt.orderReadback = readback
        receipt.action = ActionResult(
            attempted: false,
            succeeded: true,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "focused_dialog_button_ready",
            unlockPathProven: false
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    let pressed = pressUniqueFocusedDialogButton(
        focusedDialog.confirmButtons
    )
    let confirmed = pressed.pressed
    if confirmed { usleep(120_000) }
    let brokerResult = confirmed
        ? acknowledgeBrokerResult(
            expectedKind: "submit",
            command: command
          ) : nil
    readback = OrderReadback(
        code: readback.code,
        side: readback.side,
        price: readback.price,
        quantity: readback.quantity,
        fieldMappingProven: readback.fieldMappingProven,
        submitControlCount: readback.submitControlCount,
        submitted: confirmed,
        saved: confirmed,
        started: true,
        formCleared: nil,
        clickMode: pressed.mode,
        observedAt: isoTimestamp()
    )
    receipt.status = confirmed ? "submit_confirmed" : "order_confirmation_key_failed"
    receipt.reason = confirmed
        ? "exact focused transaction confirmation received one native button action"
        : "the unique focused transaction confirmation could not be pressed"
    receipt.orderReadback = readback
    receipt.resultReadback = brokerResult
    receipt.action = ActionResult(
        attempted: true,
        succeeded: confirmed,
        requiresUserInput: false,
        confirmPressed: confirmed,
        confirmationMode: pressed.mode,
        unlockPathProven: false
    )
    receipt.timingMs = milliseconds(since: started)
    return receipt
}

private func performCancel(arguments: [String], selectionProbeOnly: Bool) -> Receipt {
    let started = DispatchTime.now()
    let explicitFlag = selectionProbeOnly
        ? "--allow-cancel-selection-probe" : "--allow-single-cancel"
    let navigation = openCancelSurface(arguments: [
        "--allow-readonly-navigation",
        "--expected-fingerprint",
        option("--expected-fingerprint", in: arguments),
    ])
    var receipt = navigation
    guard arguments.contains(explicitFlag),
          let input = parseCancelInput(arguments) else {
        receipt.status = selectionProbeOnly
            ? "cancel_selection_arguments_invalid" : "cancel_arguments_invalid"
        receipt.reason = "exact order tuple, numeric order id, masked account and explicit action flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard navigation.status == "cancel_surface_ready" else {
        receipt.status = "cancel_surface_unproven"
        receipt.reason = "unique account-bound native cancel table is required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    let observation = observe(command: selectionProbeOnly
        ? "probe-cancel-selection" : "cancel-order", auditTables: true)
    receipt = observation.receipt
    guard observation.receipt.surfaceState == "query_only",
          observation.receipt.tradeAccountFingerprintCount == 1,
          observation.receipt.tradeAccountFingerprint
            == input.order.expectedFingerprint,
          observation.receipt.tableShapes.count == 1,
          let tableBounds = observation.receipt.tableShapes[0].bounds,
          let rowBounds = observation.receipt.tableShapes[0].rowBounds,
          let running = observation.runningApplication,
          let windowBounds = observation.receipt.windowBounds,
          let baselineCapture = captureFounderWindow(
            pid: running.processIdentifier,
            windowBounds: windowBounds
          ) else {
        receipt.status = "cancel_table_capture_unproven"
        receipt.reason = "cancel table geometry, account binding or window capture is incomplete"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let baselineTokens = recognizeTableText(
        image: baselineCapture.0,
        screenBounds: baselineCapture.1,
        shapes: observation.receipt.tableShapes
    )
    let query = structuredQueryReadback(
        kind: "today-orders",
        tokens: baselineTokens,
        tableShapes: observation.receipt.tableShapes,
        navigationLabelCount: 1,
        navigationClickMode: "ocr_guarded_coordinate"
    )
    // Select by the target's exact identity cells, not unrelated rows' status
    // or fill OCR confidence. Python already reconciled the order's state.
    let targetIndices = query.rows.enumerated().compactMap { index, row in
        cancelRowMatchesWithBoundedSide(row, input: input) ? index : nil
    }
    let mode = targetIndices.count == 1 ? cancelRowProofMode(
        query: query, tokens: baselineTokens, shape: observation.receipt.tableShapes[0],
        targetIndex: targetIndices[0], input: input
    ) : nil
    guard let selectionProofMode = mode,
          query.rows.count == rowBounds.count,
          targetIndices.count == 1 else {
        receipt.status = "cancel_target_not_unique"
        receipt.reason = "exact order-id/code/side/price/quantity row was not unique on the cancel table"
        receipt.cancelReadback = CancelReadback(
            orderId: input.orderId,
            code: input.order.code,
            side: input.order.side,
            price: input.order.priceText,
            quantity: input.order.quantity,
            orderStatus: "",
            targetMatchCount: targetIndices.count,
            selectionProven: false,
            selectionProofMode: "none",
            cancelControlCount: 0,
            cancelClicked: false,
            confirmationPressed: false,
            confirmationMode: "none",
            observedAt: isoTimestamp()
        )
        receipt.queryReadback = query
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let targetIndex = targetIndices[0]
    let targetRow = query.rows[targetIndex]
    receipt.queryReadback = query
    let deselectTokens = actionStripTokens(
        baselineTokens,
        label: "全不选",
        window: windowBounds
    )
    let cancelTokens = actionStripTokens(
        baselineTokens,
        label: "撤单",
        window: windowBounds
    )
    guard deselectTokens.count == 1,
          cancelTokens.count == 1,
          let deselectPoint = pointForSubstring("全不选", in: deselectTokens[0]),
          let cancelPoint = pointForSubstring("撤单", in: cancelTokens[0]) else {
        receipt.status = "cancel_controls_unproven"
        receipt.reason = "unique deselect-all and cancel action controls were not proven"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    if selectionProbeOnly {
        receipt.status = "cancel_target_ready"
        receipt.reason = "exact active order row and unique cancel controls were proven without changing selection"
        receipt.cancelReadback = CancelReadback(
            orderId: input.orderId,
            code: input.order.code,
            side: input.order.side,
            price: input.order.priceText,
            quantity: input.order.quantity,
            orderStatus: targetRow["状态说明"] ?? "",
            targetMatchCount: 1,
            selectionProven: false,
            selectionProofMode: selectionProofMode,
            cancelControlCount: 1,
            cancelClicked: false,
            confirmationPressed: false,
            confirmationMode: "none",
            observedAt: isoTimestamp()
        )
        receipt.action = ActionResult(
            attempted: false,
            succeeded: true,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    guard postSingleLeftClick(at: deselectPoint) else {
        receipt.status = "cancel_deselect_failed"
        receipt.reason = "unique deselect-all control could not be clicked"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(120_000)
    guard let deselectedCapture = captureFounderWindow(
        pid: running.processIdentifier,
        windowBounds: windowBounds
    ) else {
        receipt.status = "cancel_deselected_capture_unproven"
        receipt.reason = "post-deselect cancel table capture failed"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let checkboxPoint = CGPoint(
        x: tableBounds.x + 9,
        y: rowBounds[targetIndex].y + rowBounds[targetIndex].height / 2
    )
    guard postSingleLeftClick(at: checkboxPoint) else {
        receipt.status = "cancel_target_selection_failed"
        receipt.reason = "exact target-row checkbox could not be clicked"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(120_000)
    guard let selectedCapture = captureFounderWindow(
        pid: running.processIdentifier,
        windowBounds: windowBounds
    ), cancelSelectionProven(
        before: deselectedCapture.0,
        after: selectedCapture.0,
        screenBounds: selectedCapture.1,
        tableBounds: tableBounds,
        rowBounds: rowBounds,
        targetIndex: targetIndex
    ) else {
        _ = postSingleLeftClick(at: deselectPoint)
        receipt.status = "cancel_target_selection_unproven"
        receipt.reason = "only the exact target checkbox did not produce a unique visual state delta"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    // A list refresh/reorder after the first capture must not change the
    // identity of the selected row. Re-read that row before the cancel action.
    let selectedTokens = recognizeTableText(image: selectedCapture.0, screenBounds: selectedCapture.1,
        shapes: observation.receipt.tableShapes)
    let selectedQuery = structuredQueryReadback(kind: "today-orders", tokens: selectedTokens,
        tableShapes: observation.receipt.tableShapes, navigationLabelCount: 1,
        navigationClickMode: "ocr_guarded_coordinate")
    guard cancelRowProofMode(query: selectedQuery, tokens: selectedTokens,
        shape: observation.receipt.tableShapes[0], targetIndex: targetIndex, input: input) != nil else {
        _ = postSingleLeftClick(at: deselectPoint)
        receipt.status = "cancel_selected_identity_changed"
        receipt.reason = "selected row no longer proves the requested exact order identity"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }

    guard postSingleLeftClick(at: cancelPoint) else {
        _ = postSingleLeftClick(at: deselectPoint)
        receipt.status = "cancel_click_failed"
        receipt.reason = "unique cancel action control could not be clicked"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(180_000)
    let postClick = observe(command: "cancel-order")
    let focusedDialog = focusedCancelDialogControls(postClick)
    let confirmationCandidate = focusedDialog.markerPresent
        || !focusedDialog.confirmButtons.isEmpty
        || postClick.receipt.windowCount > observation.receipt.windowCount
    let confirmationMarker = focusedDialog.markerPresent
    var confirmationPressed = false
    var confirmationMode = "none"
    var brokerResult: BrokerResultReadback?
    if confirmationCandidate && confirmationMarker {
        let pressed = pressUniqueFocusedDialogButton(
            focusedDialog.confirmButtons
        )
        confirmationPressed = pressed.pressed
        confirmationMode = pressed.mode
        if confirmationPressed {
            usleep(120_000)
            brokerResult = acknowledgeBrokerResult(
                expectedKind: "cancel",
                command: "cancel-order"
            )
        }
    }
    let confirmationUnproven = confirmationCandidate && !confirmationPressed
    receipt = postClick.receipt
    let serviceAccepted = brokerResult?.messageMatched == true
    receipt.status = confirmationUnproven
        ? "cancel_confirmation_unproven"
        : serviceAccepted
            ? "cancel_service_accepted"
            : confirmationPressed
                ? "cancel_confirmation_pressed_result_unproven"
                : "cancel_clicked"
    receipt.reason = confirmationUnproven
        ? "cancel was clicked but an exact broker confirmation could not be proven; reconcile only"
        : serviceAccepted
            ? "the exact cancel action was accepted by the service and awaits terminal table readback"
            : confirmationPressed
            ? "the exact cancel action was confirmed but its service result was not observed; reconcile only"
            : "only the exact order row received one direct cancel action; reconciliation is required"
    receipt.cancelReadback = CancelReadback(
        orderId: input.orderId,
        code: input.order.code,
        side: input.order.side,
        price: input.order.priceText,
        quantity: input.order.quantity,
        orderStatus: targetRow["状态说明"] ?? "",
        targetMatchCount: 1,
        selectionProven: true,
        selectionProofMode: selectionProofMode,
        cancelControlCount: 1,
        cancelClicked: true,
        confirmationPressed: confirmationPressed,
        confirmationMode: confirmationMode,
        observedAt: isoTimestamp()
    )
    receipt.resultReadback = brokerResult
    receipt.action = ActionResult(
        attempted: true,
        succeeded: !confirmationUnproven,
        requiresUserInput: false,
        confirmPressed: confirmationPressed,
        confirmationMode: confirmationMode,
        unlockPathProven: false
    )
    receipt.timingMs = milliseconds(since: started)
    return receipt
}

private func refreshHistoryQuery(
    original: Observation, current: Observation, fingerprint: String, requestedDate: String
) -> Observation? {
    guard let originalWindow = original.primaryWindow,
          let originalPID = original.runningApplication?.processIdentifier,
          let originalBounds = original.receipt.windowBounds else { return nil }
    func matches(_ observation: Observation) -> Bool {
        return ["trade_ready", "query_only"].contains(observation.receipt.surfaceState)
            && observation.receipt.appActive && observation.receipt.screenLocked == false
            && observation.receipt.tradeAccountFingerprintCount == 1
            && observation.receipt.tradeAccountFingerprint == fingerprint
            && observation.runningApplication?.processIdentifier == originalPID
            && observation.primaryWindow.map { CFEqual($0, originalWindow) } == true
            && sameWindowBounds(observation.receipt.windowBounds, originalBounds)
            && (requestedDate.isEmpty || observedHistoryDates(observation)
                == HistoryDateRange(start: requestedDate, end: requestedDate))
    }
    guard matches(current),
          let dates = observedHistoryDates(current),
          let capture = captureFounderWindow(pid: originalPID, windowBounds: originalBounds) else { return nil }
    let refresh = guardedHistoryRefreshPoint(
        tokens: recognizeText(image: capture.0, screenBounds: capture.1), window: originalBounds
    )
    // OCR can outlive the identity/date observation that preceded it.
    let beforeClick = observe(command: "read-query")
    guard matches(beforeClick), observedHistoryDates(beforeClick) == dates,
          refresh.count == 1, let point = refresh.point,
          postSingleLeftClick(at: point) else { return nil }
    usleep(500_000)
    let after = observe(command: "read-query", auditTables: true)
    return matches(after) && observedHistoryDates(after) == dates ? after : nil
}

// AppKit exposes traffic-light/sharing-indicator chrome as a separate AXDialog window.
// This is the same anonymous chrome recognized by the notice validator, with
// direct button topology and exact geometry bound to the primary login window.
private func resetFrameChromeWindows(_ windows: [AXUIElement], primary: AXUIElement) -> [AXUIElement] {
    guard let parent = bounds(of: primary) else { return [] }
    func children(_ element: AXUIElement, _ key: String) -> [AXUIElement]? {
        var value: CFTypeRef?
        let error = AXUIElementCopyAttributeValue(element, key as CFString, &value)
        if error == .attributeUnsupported || error == .noValue { return [] }
        guard error == .success, let result = value as? [AXUIElement] else { return nil }
        return result
    }
    func buttonTitle(_ element: AXUIElement) -> String? {
        var value: CFTypeRef?
        let error = AXUIElementCopyAttributeValue(element, kAXTitleAttribute as CFString, &value)
        if error == .attributeUnsupported || error == .noValue { return "" }
        guard error == .success else { return nil }
        return value as? String
    }
    return windows.filter { window in
        guard !CFEqual(window, primary), stringAttribute(window, kAXRoleAttribute) == "AXWindow",
              stringAttribute(window, kAXTitleAttribute) == "Window",
              let area = bounds(of: window), let buttons = children(window, kAXChildrenAttribute),
              let sheets = children(window, "AXSheets"), sheets.isEmpty,
              [1, 3].contains(buttons.count),
              buttons.allSatisfy({ stringAttribute($0, kAXRoleAttribute) == "AXButton"
                  && (children($0, kAXChildrenAttribute)?.isEmpty == true)
                  && (children($0, "AXSheets")?.isEmpty == true) }),
              abs(area.x - parent.x - 10) <= 1,
              [4.0, 7.0].contains(where: { abs(area.y - parent.y - $0) <= 1 }),
              abs(area.width - 66) <= 1, abs(area.height - 20) <= 1,
              area.x + area.width <= parent.x + 100, area.y + area.height <= parent.y + 40
        else { return false }
        let titles = buttons.map { buttonTitle($0) }
        guard titles.allSatisfy({ $0 != nil }) else { return false }
        let subroles = buttons.map { stringAttribute($0, kAXSubroleAttribute) }
        let sharingIndicator = buttons.count == 1 && subroles == [""]
            && titles == ["WindowSharingSessionButton"]
            && bounds(of: buttons[0]).map { abs($0.x - area.x + 1) <= 1
                && abs($0.y - area.y + 1) <= 1
                && abs($0.width - area.width - 2) <= 1
                && abs($0.height - area.height - 2) <= 1 } == true
        return sharingIndicator || (buttons.count == 3 && titles.allSatisfy({ $0 == "" })
            && Set(subroles) == Set(["AXCloseButton", "AXMinimizeButton", "AXZoomButton"]))
    }
}

// Fail closed on partial graphs, residual sheets, or a replacement modal.
private func resetGraphIsModalFree(_ roots: [AXUIElement], allowedLoginWindows: [AXUIElement] = [], rejected: (String) -> Void = { _ in }) -> Bool {
    var visited: [AXUIElement] = []
    func walk(_ node: AXUIElement, _ depth: Int) -> Bool {
        if visited.contains(where: { CFEqual($0, node) }) { return true }
        guard depth <= maximumDepth, visited.count < maximumNodes else { rejected("graph_limit"); return false }
        visited.append(node)
        func text(_ key: String, required: Bool = false) -> String? {
            var value: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(node, key as CFString, &value)
            if !required && (error == .attributeUnsupported || error == .noValue) { return "" }
            guard error == .success, let result = value as? String else { rejected("unreadable_" + key); return nil }
            return result
        }
        guard let role = text(kAXRoleAttribute, required: true) else { return false }
        guard !role.isEmpty else { rejected("empty_" + kAXRoleAttribute); return false }
        guard let subrole = text(kAXSubroleAttribute),
              let description = text(kAXDescriptionAttribute) else { return false }
        let allowedLoginRoot = depth == 0 && role == "AXWindow"
            && allowedLoginWindows.contains(where: { CFEqual($0, node) })
        guard role != "AXSheet", role != "AXDialog",
              (subrole != "AXDialog" || allowedLoginRoot), description.lowercased() != "alert" else {
            rejected("modal_role=" + role + ":subrole=" + subrole + ":alert="
                + String(description.lowercased() == "alert") + ":depth=" + String(depth)
                + ":allowed_login_root=" + String(allowedLoginRoot)
                + ":title_is_Window=" + String(stringAttribute(node, kAXTitleAttribute) == "Window")
                + ":bounds=" + (bounds(of: node).map { "\($0.x),\($0.y),\($0.width),\($0.height)" } ?? "unproven")
                + ":direct_child_roles=" + ((attribute(node, kAXChildrenAttribute) as? [AXUIElement])?.map {
                    stringAttribute($0, kAXRoleAttribute) + "/" + stringAttribute($0, kAXSubroleAttribute)
                }.joined(separator: ",") ?? "unproven"))
            return false
        }
        for key in [kAXChildrenAttribute, "AXSheets"] {
            var value: CFTypeRef?
            let error = AXUIElementCopyAttributeValue(node, key as CFString, &value)
            if error == .attributeUnsupported || error == .noValue { continue }
            guard error == .success, let children = value as? [AXUIElement] else { rejected("unreadable_" + key); return false }
            for child in children where !walk(child, depth + 1) { return false }
        }
        return true
    }
    return roots.allSatisfy { walk($0, 0) }
}

private var resetPreparationDiagnostic = ""
private var resetAlertAcknowledged = false
private var resetClearedLoginWindow: AXUIElement? = nil

private func prepareRejectedSession(_ original: Observation, expected: String) -> (Observation?, Bool) {
    resetPreparationDiagnostic = ""
    resetAlertAcknowledged = false
    resetClearedLoginWindow = nil
    guard let app = original.applicationElement, let primary = original.primaryWindow,
          let pid = original.runningApplication?.processIdentifier else { return (nil, false) }
    func elements(_ node: AXUIElement, _ name: String, optional: Bool = true) -> [AXUIElement]? {
        var value: CFTypeRef?
        let result = AXUIElementCopyAttributeValue(node, name as CFString, &value)
        if optional && (result == .attributeUnsupported || result == .noValue) { return [] }
        guard result == .success, let rows = value as? [AXUIElement] else { return nil }
        return rows
    }
    guard let windows = elements(app, kAXWindowsAttribute, optional: false) else { return (nil, false) }
    let notices = secondaryClientLoginNotices(windows, primary: primary, expected: expected).0
    if notices.isEmpty {
        return resetGraphIsModalFree(windows,
            allowedLoginWindows: (original.receipt.surfaceState == "client_login_required" ? [primary] : [])
                + resetFrameChromeWindows(windows, primary: primary), rejected: { resetPreparationDiagnostic = $0 })
            && dismissLoginSuccessNotice(original, expected: expected, allowDismiss: false).0
            ? (original, false) : (nil, false)
    }
    guard notices.count == 1 else { return (nil, false) }
    let current = observe(command: "terminate-rejected-session")
    guard current.runningApplication?.processIdentifier == pid,
          current.receipt.screenLocked == false, current.receipt.accessibilityTrusted,
          current.receipt.tradeAccountFingerprint == expected,
          current.receipt.tradeAccountFingerprintCount == 1,
          ["authentication_required", "client_login_required"].contains(current.receipt.surfaceState),
          !["account_locked", "attempt_budget_exhausted"].contains(current.receipt.unlockFailureCategory ?? ""),
          current.receipt.unlockRemainingAttempts.map({ $0 > 1 }) ?? true,
          current.primaryWindow.map({ CFEqual($0, primary) }) == true,
          let currentApp = current.applicationElement else { return (nil, false) }
    guard let freshWindows = elements(currentApp, kAXWindowsAttribute, optional: false) else { return (nil, false) }
    let fresh = secondaryClientLoginNotices(freshWindows, primary: primary, expected: expected).0
    guard fresh.count == 1, CFEqual(fresh[0].window, notices[0].window),
          let sheet = fresh[0].sheet, let originalSheet = notices[0].sheet,
          let button = fresh[0].button, let originalButton = notices[0].button,
          CFEqual(sheet, originalSheet), CFEqual(button, originalButton)
    else { return (nil, false) }
    // A failed AX call can still have acted; preserve its request separately.
    guard AXUIElementPerformAction(button, kAXPressAction as CFString) == .success
    else { resetPreparationDiagnostic = "alert_press_result_unproven"; return (nil, true) }
    resetAlertAcknowledged = true
    for _ in 0..<8 {
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
        let after = observe(command: "terminate-rejected-session")
        guard after.runningApplication?.processIdentifier == pid,
              after.receipt.screenLocked == false else {
            resetPreparationDiagnostic = "post_alert_process_or_machine_changed"
            return (nil, true)
        }
        if after.receipt.tradeAccountFingerprintCount > 0,
           (after.receipt.tradeAccountFingerprintCount != 1
                || after.receipt.tradeAccountFingerprint != expected) {
            resetPreparationDiagnostic = "post_alert_account_changed"
            return (nil, true)
        }
        if let afterPrimary = after.primaryWindow, !CFEqual(afterPrimary, primary) {
            resetPreparationDiagnostic = "post_alert_window_changed"
            return (nil, true)
        }
        // Closing a sheet can briefly hide AX attributes. Spend the existing
        // read budget on fresh proof without pressing the alert again.
        guard after.receipt.tradeAccountFingerprintCount == 1,
              after.receipt.tradeAccountFingerprint == expected,
              after.primaryWindow != nil, let afterApp = after.applicationElement,
              let afterWindows = elements(afterApp, kAXWindowsAttribute, optional: false) else {
            resetPreparationDiagnostic = "post_alert_identity_or_graph_pending"
            continue
        }
        // Re-classify the same login window with no sheet, and recursively
        // check all windows/attachments before accepting disappearance.
        let clear = secondaryClientLoginNotices(afterWindows, primary: primary,
            expected: expected, allowClearedLogin: true).0
        guard resetGraphIsModalFree(afterWindows,
            allowedLoginWindows: [notices[0].window] + (after.receipt.surfaceState == "client_login_required" ? [primary] : [])
                + resetFrameChromeWindows(afterWindows, primary: primary), rejected: { resetPreparationDiagnostic = $0 }) else { continue }
        guard clear.count == 1, clear[0].sheet == nil,
              CFEqual(clear[0].window, notices[0].window) else {
            resetPreparationDiagnostic = "post_alert_login_window_not_uniquely_cleared"
            continue
        }
        let notice = dismissLoginSuccessNotice(after, expected: expected, allowDismiss: false,
            clearedResetLoginWindow: clear[0].window)
        guard notice.0 else {
            resetPreparationDiagnostic = "post_alert_notice_check:" + notice.2
            continue
        }
        resetClearedLoginWindow = clear[0].window
        return (after, true)
    }
    return (nil, true)
}

private func terminateRejectedSession(arguments: [String]) -> Receipt {
    let original = observe(command: "terminate-rejected-session")
    var receipt = original.receipt
    receipt.action = ActionResult(attempted: false, succeeded: false, requiresUserInput: false,
        confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
    let expected = option("--expected-fingerprint", in: arguments)
    let apps = NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier)
    guard arguments.contains("--allow-session-reset"), validFingerprint(expected),
          receipt.accessibilityTrusted, receipt.screenLocked == false,
          receipt.tradeAccountFingerprintCount == 1, receipt.tradeAccountFingerprint == expected,
          ["authentication_required", "client_login_required"].contains(receipt.surfaceState),
          !["account_locked", "attempt_budget_exhausted"].contains(receipt.unlockFailureCategory ?? ""),
          receipt.unlockRemainingAttempts.map({ $0 > 1 }) ?? true,
          apps.count == 1, let app = apps.first,
          original.runningApplication?.processIdentifier == app.processIdentifier else {
        receipt.status = "session_reset_unproven"
        receipt.reason = "one bound unlocked-machine rejected session was not proven"
        return receipt
    }
    receipt.sessionResetEvidence = SessionResetEvidence(processID: app.processIdentifier)
    let prepared = prepareRejectedSession(original, expected: expected)
    receipt.sessionResetEvidence?.alertAcknowledgmentRequested = prepared.1
    receipt.sessionResetEvidence?.alertAcknowledged = resetAlertAcknowledged
    receipt.action = ActionResult(attempted: prepared.1, succeeded: false, requiresUserInput: false,
        confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
    guard prepared.0 != nil else {
        receipt.action = ActionResult(attempted: prepared.1, succeeded: false, requiresUserInput: false,
            confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
        receipt.status = "session_reset_precondition_blocked"
        receipt.reason = "reset preparation or exact known-alert disappearance was not proven; termination not requested: " + resetPreparationDiagnostic
        return receipt
    }
    let fresh = observe(command: "terminate-rejected-session")
    guard fresh.receipt.screenLocked == false,
          fresh.receipt.accessibilityTrusted,
          ["authentication_required", "client_login_required"].contains(fresh.receipt.surfaceState),
          !["account_locked", "attempt_budget_exhausted"].contains(fresh.receipt.unlockFailureCategory ?? ""),
          fresh.receipt.unlockRemainingAttempts.map({ $0 > 1 }) ?? true,
          fresh.receipt.tradeAccountFingerprintCount == 1, fresh.receipt.tradeAccountFingerprint == expected,
          fresh.runningApplication?.processIdentifier == app.processIdentifier,
          NSRunningApplication.runningApplications(withBundleIdentifier: bundleIdentifier).count == 1,
          let originalWindow = original.primaryWindow, let freshWindow = fresh.primaryWindow,
          CFEqual(originalWindow, freshWindow) else {
        receipt.status = "session_reset_unproven"
        receipt.reason = "account or process changed before termination"
        return receipt
    }
    var rawWindows: CFTypeRef?
    guard let freshApplication = fresh.applicationElement,
          AXUIElementCopyAttributeValue(freshApplication, kAXWindowsAttribute as CFString, &rawWindows) == .success,
          let freshWindows = rawWindows as? [AXUIElement] else {
        receipt.status = "session_reset_precondition_blocked"
        receipt.reason = "fresh window list unproven; termination not requested"
        return receipt
    }
    let cleared = secondaryClientLoginNotices(freshWindows, primary: freshWindow,
        expected: expected, allowClearedLogin: true).0.filter { $0.sheet == nil }
    let sameClearedWindow = resetClearedLoginWindow.map { bound in
        cleared.count == 1 && CFEqual(cleared[0].window, bound)
    } ?? cleared.isEmpty
    guard sameClearedWindow,
          dismissLoginSuccessNotice(fresh, expected: expected, allowDismiss: false,
              clearedResetLoginWindow: resetClearedLoginWindow).0,
          resetGraphIsModalFree(freshWindows, allowedLoginWindows:
              (fresh.receipt.surfaceState == "client_login_required" ? [freshWindow] : [])
              + cleared.map { $0.window } + resetFrameChromeWindows(freshWindows, primary: freshWindow)) else {
        receipt.status = "session_reset_precondition_blocked"
        receipt.reason = "fresh complete modal-free graph not proven; termination not requested"
        return receipt
    }
    receipt.sessionResetEvidence?.preconditionProven = true
    receipt.sessionResetEvidence?.terminationRequested = true
    let accepted = app.terminate()
    receipt.sessionResetEvidence?.terminationAccepted = accepted
    for _ in 0..<40 {
        if app.isTerminated { break }
        RunLoop.current.run(until: Date(timeIntervalSinceNow: 0.05))
    }
    receipt.sessionResetEvidence?.processExitProven = app.isTerminated
    receipt.action = ActionResult(attempted: true, succeeded: accepted && app.isTerminated,
        requiresUserInput: false, confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
    receipt.status = receipt.action?.succeeded == true ? "session_terminated" : "session_reset_unproven"
    receipt.reason = "fixed bundle termination only; authentication and orders remain unproved"
    return receipt
}

private func readQuery(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    let initial = observe(command: "read-query")
    var receipt = initial.receipt
    let kind = option("--kind", in: arguments)
    let expectedFingerprint = option("--expected-fingerprint", in: arguments)
    let labelByKind = [
        "positions": "持仓",
        "today-orders": "当日委托",
        "today-trades": "当日成交",
        "history-orders": "历史委托",
        "history-trades": "历史成交",
        "funds": "资金明细",
    ]
    guard arguments.contains("--allow-query-navigation"),
          var label = labelByKind[kind],
          validFingerprint(expectedFingerprint) else {
        receipt.status = "query_arguments_invalid"
        receipt.reason = "known query kind, masked account, and explicit query-navigation flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    if kind == "positions", receipt.surfaceState == "query_only" {
        label = "资金股份"
    }
    guard ["trade_ready", "query_only"].contains(receipt.surfaceState),
          receipt.tradeAccountFingerprintCount == 1,
          receipt.tradeAccountFingerprint == expectedFingerprint,
          activateFounder(initial) else {
        receipt.status = "query_surface_unproven"
        receipt.reason = "unlocked account-bound Founder window could not be activated"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    var finalReadback: QueryReadback?
    var finalReceipt = receipt
    var lastLabelCount = 0
    // Python owns the targeted reread. Avoid nesting two helper captures
    // inside each of its two attempts; standalone helper callers keep two.
    let captures = arguments.contains("--single-capture") ? 1 : 2
    for _ in 0..<captures {
        let current = observe(command: "read-query")
        guard ["trade_ready", "query_only"].contains(current.receipt.surfaceState),
              current.receipt.tradeAccountFingerprintCount == 1,
              current.receipt.tradeAccountFingerprint == expectedFingerprint,
              let running = current.runningApplication,
              let windowBounds = current.receipt.windowBounds,
              let capture = captureFounderWindow(
                pid: running.processIdentifier,
                windowBounds: windowBounds
              ) else {
            break
        }
        let tokens = recognizeText(
            image: capture.0,
            screenBounds: capture.1
        )
        let navigation = guardedQueryNavigationPoint(
            label: label,
            kind: kind,
            surfaceState: current.receipt.surfaceState,
            tokens: tokens,
            window: windowBounds
        )
        lastLabelCount = navigation.count
        guard navigation.count == 1,
              let clickPoint = navigation.point,
              postSingleLeftClick(at: clickPoint) else {
            break
        }
        usleep(500_000)
        var finalObservation = observe(command: "read-query", auditTables: true)
        guard ["trade_ready", "query_only"].contains(
            finalObservation.receipt.surfaceState
        ),
              finalObservation.receipt.tradeAccountFingerprintCount == 1,
              finalObservation.receipt.tradeAccountFingerprint
                == expectedFingerprint else {
            break
        }
        let requestedDate = option("--history-trade-date", in: arguments)
        if !requestedDate.isEmpty {
            guard ["history-orders", "history-trades"].contains(kind),
                  setHistoryDates(finalObservation, target: requestedDate, fingerprint: expectedFingerprint) else {
                receipt.status = "history_date_set_unproven"
                receipt.reason = "exact account-bound date controls could not be set and read back"
                receipt.timingMs = milliseconds(since: started)
                return receipt
            }
            finalObservation = observe(command: "read-query", auditTables: true)
        }
        if arguments.contains("--refresh-history-query"),
           ["history-orders", "history-trades"].contains(kind) {
            guard let refreshed = refreshHistoryQuery(
                original: initial, current: finalObservation,
                fingerprint: expectedFingerprint, requestedDate: requestedDate
            ) else { break }
            finalObservation = refreshed
        }
        if !requestedDate.isEmpty,
           observedHistoryDates(finalObservation) != HistoryDateRange(start: requestedDate, end: requestedDate) { break }
        finalReceipt = finalObservation.receipt
        finalReadback = capturedQueryReadback(
            kind: kind,
            observation: finalObservation
        )
        if finalReadback?.parsingProven == true {
            break
        }
    }
    receipt = finalReceipt
    guard let queryReadback = finalReadback else {
        receipt.status = "query_navigation_unproven"
        receipt.reason = "the requested read-only query label was not uniquely located or captured"
        receipt.queryReadback = QueryReadback(
            kind: kind,
            captureProven: false,
            navigationLabelCount: lastLabelCount,
            navigationClickMode: "none",
            headers: [],
            rows: [],
            summaryValues: [:],
            rowCount: 0,
            parsingProven: false,
            emptyStateProven: false,
            criticalConfidenceFloor: minimumCriticalOCRConfidence,
            criticalConfidenceProven: false,
            minimumCriticalConfidenceObserved: nil,
            lowConfidenceCriticalHeaders: [],
            ocrLineCount: 0,
            observedAt: isoTimestamp()
        )
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let proven = queryReadback.parsingProven
    receipt.status = proven ? "query_read" : "query_parse_unproven"
    receipt.reason = proven
        ? "same-account Founder query table passed structured local OCR validation"
        : "Founder query capture did not pass structured field validation"
    receipt.action = ActionResult(
        attempted: true,
        succeeded: proven,
        requiresUserInput: false,
        confirmPressed: false,
        confirmationMode: "ocr_guarded_coordinate",
        unlockPathProven: false
    )
    receipt.queryReadback = queryReadback
    receipt.timingMs = milliseconds(since: started)
    return receipt
}

private func openOrderSurface(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    let initial = observe(command: "open-order-surface")
    var receipt = initial.receipt
    let side = option("--side", in: arguments).lowercased()
    let expectedFingerprint = option("--expected-fingerprint", in: arguments)
    guard arguments.contains("--allow-readonly-navigation"),
          ["buy", "sell"].contains(side),
          validFingerprint(expectedFingerprint) else {
        receipt.status = "order_navigation_arguments_invalid"
        receipt.reason = "side, masked account, and explicit read-only navigation flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard ["trade_ready", "query_only"].contains(receipt.surfaceState),
          receipt.tradeAccountFingerprintCount == 1,
          receipt.tradeAccountFingerprint == expectedFingerprint else {
        receipt.status = "order_navigation_surface_unproven"
        receipt.reason = "account-bound unlocked Founder surface is required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    if receipt.surfaceState == "trade_ready", receipt.side == side,
       receipt.capabilities.prepare, receipt.capabilities.submit {
        receipt.status = "order_surface_ready"
        receipt.reason = "requested native order surface was already ready"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard activateFounder(initial),
          let running = initial.runningApplication,
          let windowBounds = receipt.windowBounds,
          let capture = captureFounderWindow(
            pid: running.processIdentifier,
            windowBounds: windowBounds
          ) else {
        receipt.status = "order_navigation_capture_unproven"
        receipt.reason = "Founder top navigation could not be captured"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let label = side == "buy" ? "买入" : "卖出"
    let tokens = recognizeText(
        image: capture.0,
        screenBounds: capture.1
    )
    let navigation = guardedTopNavigationPoint(
        label: label,
        tokens: tokens,
        window: windowBounds
    )
    guard navigation.count == 1,
          let point = navigation.point,
          postSingleLeftClick(at: point) else {
        receipt.status = "order_navigation_label_unproven"
        receipt.reason = "requested top-level order label was not uniquely located"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(500_000)
    let final = observe(command: "open-order-surface", auditTables: true)
    var result = final.receipt
    let proven = result.surfaceState == "trade_ready"
        && result.side == side
        && result.tradeAccountFingerprintCount == 1
        && result.tradeAccountFingerprint == expectedFingerprint
        && result.capabilities.prepare
        && result.capabilities.submit
    result.status = proven ? "order_surface_ready" : "order_navigation_unproven"
    result.reason = proven
        ? "requested native order surface was reached without submitting"
        : "top navigation was clicked but requested order surface was not proven"
    result.action = ActionResult(
        attempted: true,
        succeeded: proven,
        requiresUserInput: false,
        confirmPressed: false,
        confirmationMode: "ocr_guarded_coordinate",
        unlockPathProven: false
    )
    result.timingMs = milliseconds(since: started)
    return result
}

private func openQuerySurface(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    let initial = observe(command: "open-query-surface", auditTables: true)
    var receipt = initial.receipt
    let expectedFingerprint = option("--expected-fingerprint", in: arguments)
    guard arguments.contains("--allow-readonly-navigation"),
          validFingerprint(expectedFingerprint) else {
        receipt.status = "query_surface_arguments_invalid"
        receipt.reason = "masked account and explicit read-only navigation flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard ["trade_ready", "query_only"].contains(receipt.surfaceState),
          receipt.tradeAccountFingerprintCount == 1,
          receipt.tradeAccountFingerprint == expectedFingerprint else {
        receipt.status = "query_surface_navigation_unproven"
        receipt.reason = "account-bound unlocked Founder surface is required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard activateFounder(initial),
          let running = initial.runningApplication,
          let windowBounds = receipt.windowBounds,
          let capture = captureFounderWindow(
            pid: running.processIdentifier,
            windowBounds: windowBounds
          ) else {
        receipt.status = "query_surface_capture_unproven"
        receipt.reason = "Founder top navigation could not be captured"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let tokens = recognizeText(
        image: capture.0,
        screenBounds: capture.1
    )
    let fullQueryLabels = Set(tokens.compactMap { token -> String? in
        let centerY = token.bounds.y + token.bounds.height / 2
        let normalizedY = (centerY - windowBounds.y) / windowBounds.height
        let text = token.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard (0.015...0.12).contains(normalizedY),
              ["资金股份", "当日委托", "当日成交", "资金明细"].contains(text) else {
            return nil
        }
        return text
    })
    if receipt.surfaceState == "query_only",
       receipt.tableShapes.count == 1,
       receipt.tableShapes[0].auditComplete,
       fullQueryLabels.count >= 3 {
        receipt.status = "query_surface_ready"
        receipt.reason = "native full-query surface was already structurally proven"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let navigation = guardedTopNavigationPoint(
        label: "查询",
        tokens: tokens,
        window: windowBounds
    )
    guard navigation.count == 1,
          let point = navigation.point,
          postSingleLeftClick(at: point) else {
        receipt.status = "query_surface_label_unproven"
        receipt.reason = "top-level query label was not uniquely located"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(500_000)
    let final = observe(command: "open-query-surface", auditTables: true)
    var result = final.receipt
    var queryLabelsProven = false
    if let finalRunning = final.runningApplication,
       let finalBounds = result.windowBounds,
       let finalCapture = captureFounderWindow(
        pid: finalRunning.processIdentifier,
        windowBounds: finalBounds
       ) {
        let finalTokens = recognizeText(
            image: finalCapture.0,
            screenBounds: finalCapture.1
        )
        let labels = Set(finalTokens.compactMap { token -> String? in
            let centerY = token.bounds.y + token.bounds.height / 2
            let normalizedY = (centerY - finalBounds.y) / finalBounds.height
            let text = token.text.trimmingCharacters(in: .whitespacesAndNewlines)
            guard (0.015...0.12).contains(normalizedY),
                  ["资金股份", "当日委托", "当日成交", "资金明细"].contains(text) else {
                return nil
            }
            return text
        })
        queryLabelsProven = labels.count >= 3
    }
    let proven = result.surfaceState == "query_only"
        && result.tradeAccountFingerprintCount == 1
        && result.tradeAccountFingerprint == expectedFingerprint
        && queryLabelsProven
    result.status = proven ? "query_surface_ready" : "query_surface_navigation_unproven"
    result.reason = proven
        ? "native full-query surface was reached without submitting"
        : "top query navigation was clicked but query surface was not proven"
    result.action = ActionResult(
        attempted: true,
        succeeded: proven,
        requiresUserInput: false,
        confirmPressed: false,
        confirmationMode: "ocr_guarded_coordinate",
        unlockPathProven: false
    )
    result.timingMs = milliseconds(since: started)
    return result
}

private func openCancelSurface(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    let initial = observe(command: "open-cancel-surface", auditTables: true)
    var receipt = initial.receipt
    let expectedFingerprint = option("--expected-fingerprint", in: arguments)
    guard arguments.contains("--allow-readonly-navigation"),
          validFingerprint(expectedFingerprint) else {
        receipt.status = "cancel_surface_arguments_invalid"
        receipt.reason = "masked account and explicit read-only navigation flag are required"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    guard ["trade_ready", "query_only"].contains(receipt.surfaceState),
          receipt.tradeAccountFingerprintCount == 1,
          receipt.tradeAccountFingerprint == expectedFingerprint,
          activateFounder(initial),
          let running = initial.runningApplication,
          let windowBounds = receipt.windowBounds,
          let capture = captureFounderWindow(
            pid: running.processIdentifier,
            windowBounds: windowBounds
          ) else {
        receipt.status = "cancel_surface_navigation_unproven"
        receipt.reason = "account-bound unlocked Founder surface could not be captured"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let tokens = recognizeText(
        image: capture.0,
        screenBounds: capture.1
    )
    let actionCancel = actionStripTokens(
        tokens,
        label: "撤单",
        window: windowBounds
    )
    let deselectAll = actionStripTokens(
        tokens,
        label: "全不选",
        window: windowBounds
    )
    if receipt.tableShapes.count == 1,
       receipt.tableShapes[0].auditComplete,
       actionCancel.count == 1,
       deselectAll.count == 1 {
        receipt.status = "cancel_surface_ready"
        receipt.reason = "native cancel surface was already ready without selecting an order"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    let navigation = guardedTopNavigationPoint(
        label: "撤单",
        tokens: tokens,
        window: windowBounds
    )
    guard navigation.count == 1,
          let point = navigation.point,
          postSingleLeftClick(at: point) else {
        receipt.status = "cancel_surface_label_unproven"
        receipt.reason = "top-level cancel label was not uniquely located"
        receipt.timingMs = milliseconds(since: started)
        return receipt
    }
    usleep(500_000)
    let final = observe(command: "open-cancel-surface", auditTables: true)
    var result = final.receipt
    let proven = result.surfaceState == "query_only"
        && result.tradeAccountFingerprintCount == 1
        && result.tradeAccountFingerprint == expectedFingerprint
        && result.tableShapes.count == 1
        && result.tableShapes[0].auditComplete
    result.status = proven ? "cancel_surface_ready" : "cancel_surface_navigation_unproven"
    result.reason = proven
        ? "native cancel surface was reached without selecting or cancelling an order"
        : "top cancel navigation was clicked but a unique account-bound table was not proven"
    result.action = ActionResult(
        attempted: true,
        succeeded: proven,
        requiresUserInput: false,
        confirmPressed: false,
        confirmationMode: "ocr_guarded_coordinate",
        unlockPathProven: false
    )
    result.timingMs = milliseconds(since: started)
    return result
}

private func focusUnlock() -> Receipt {
    let observation = observe(command: "focus-unlock")
    var receipt = observation.receipt
    guard receipt.surfaceState == "authentication_required",
          observation.secureFields.count == 1,
          observation.runningApplication != nil else {
        receipt.status = "focus_unlock_unavailable"
        receipt.reason = "a unique locked trade-password field was not proven"
        receipt.action = ActionResult(
            attempted: false,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        return receipt
    }
    guard activateFounder(observation) else {
        receipt.status = "app_activation_failed"
        receipt.reason = "Founder window could not be proven frontmost"
        receipt.action = ActionResult(
            attempted: true,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        return receipt
    }
    let focusResult = AXUIElementSetAttributeValue(
        observation.secureFields[0],
        kAXFocusedAttribute as CFString,
        kCFBooleanTrue
    )
    let succeeded = focusResult == .success
    receipt.status = succeeded ? "input_focused" : "focus_failed"
    receipt.reason = succeeded
        ? "trade-password field focused; user input and confirmation are still required"
        : "trade-password field could not be focused"
    receipt.action = ActionResult(
        attempted: true,
        succeeded: succeeded,
        requiresUserInput: succeeded,
        confirmPressed: false,
        confirmationMode: "manual",
        unlockPathProven: false
    )
    return receipt
}

private func fillClientLoginFromStandardInput(arguments: [String]) -> Receipt {
    let initial = observe(command: "fill-client-login-stdin")
    var receipt = initial.receipt
    let expectedFingerprint = option("--expected-fingerprint", in: arguments)
    guard arguments.contains("--allow-stdin-secret") else {
        receipt.status = "client_login_fill_not_explicitly_enabled"
        receipt.reason = "--allow-stdin-secret is required"
        return receipt
    }
    guard validFingerprint(expectedFingerprint),
          receipt.tradeAccountFingerprint == expectedFingerprint,
          receipt.tradeAccountFingerprintCount == 1 else {
        receipt.status = "trade_account_binding_unproven"
        receipt.reason = "unique page and caller trade-account fingerprints did not match"
        return receipt
    }
    guard receipt.surfaceState == "client_login_required",
          initial.secureFields.count == 1,
          initial.clientLoginCaptchaFields.count == 1 else {
        receipt.status = "client_login_surface_unproven"
        receipt.reason = "unique client password and CAPTCHA fields were not proven"
        return receipt
    }
    guard activateFounder(initial) else {
        receipt.status = "app_activation_failed"
        receipt.reason = "Founder window could not be proven frontmost"
        return receipt
    }
    func sameLoginTarget(_ candidate: Observation) -> Bool {
        let state = candidate.receipt
        guard state.appRunning, !state.screenLocked, state.accessibilityTrusted,
              state.surfaceState == "client_login_required",
              state.tradeAccountFingerprint == expectedFingerprint,
              state.tradeAccountFingerprintCount == 1,
              candidate.secureFields.count == 1, candidate.clientLoginCaptchaFields.count == 1,
              let initialPID = initial.runningApplication?.processIdentifier,
              candidate.runningApplication?.processIdentifier == initialPID,
              let initialWindow = initial.primaryWindow, let currentWindow = candidate.primaryWindow else { return false }
        return CFEqual(initialWindow, currentWindow)
            && CFEqual(initial.secureFields[0], candidate.secureFields[0])
            && CFEqual(initial.clientLoginCaptchaFields[0], candidate.clientLoginCaptchaFields[0])
    }
    var current = observe(command: "fill-client-login-stdin")
    receipt = current.receipt
    guard sameLoginTarget(current) else {
        receipt.status = "client_login_surface_unproven"
        receipt.reason = "login account, process, window or password/CAPTCHA fields changed during activation"
        return receipt
    }
    let notice = dismissLoginSuccessNotice(current, expected: expectedFingerprint,
                                           allowClientPasswordRequiredNotice: true, allowLoginSuccessNotice: false)
    receipt.clientLoginNoticeDismissed = notice.1
    guard notice.0 else {
        receipt.status = "client_login_notice_blocked"
        receipt.reason = notice.2
        return receipt
    }
    if notice.1 {
        current = observe(command: "fill-client-login-stdin")
        guard sameLoginTarget(current),
              dismissLoginSuccessNotice(current, expected: expectedFingerprint, allowDismiss: false, allowLoginSuccessNotice: false).0 else {
            receipt.status = "client_login_surface_unproven"
            receipt.reason = "login target changed or remains blocked after validation-notice dismissal"
            return receipt
        }
    }
    guard let secret = readStandardInputSecret() else {
        receipt.status = "trade_password_input_invalid"
        receipt.reason = "stdin secret was empty, too long, or not UTF-8"
        return receipt
    }
    let clearResult = AXUIElementSetAttributeValue(
        initial.secureFields[0],
        kAXValueAttribute as CFString,
        "" as CFTypeRef
    )
    let clearProven = clearResult == .success
        && (attribute(initial.secureFields[0], kAXValueAttribute) as? String) == ""
    guard clearProven else {
        receipt.status = "trade_password_clear_failed"
        receipt.reason = "secure field could not be proven empty before password replacement"
        receipt.secureFieldClearedBeforeSet = false
        receipt.action = ActionResult(
            attempted: true,
            succeeded: false,
            requiresUserInput: false,
            confirmPressed: false,
            confirmationMode: "none",
            unlockPathProven: false
        )
        return receipt
    }

    let setResult = AXUIElementSetAttributeValue(
        initial.secureFields[0],
        kAXValueAttribute as CFString,
        secret as CFTypeRef
    )
    let focusResult = AXUIElementSetAttributeValue(
        initial.clientLoginCaptchaFields[0],
        kAXFocusedAttribute as CFString,
        kCFBooleanTrue
    )
    let afterFill = observe(command: "fill-client-login-stdin")
    let succeeded = setResult == .success && focusResult == .success
        && (attribute(initial.secureFields[0], kAXValueAttribute) as? String)?.count == secret.count
        && sameLoginTarget(afterFill)
        && dismissLoginSuccessNotice(afterFill, expected: expectedFingerprint, allowDismiss: false, allowLoginSuccessNotice: false).0
    receipt.secureFieldClearedBeforeSet = true
    receipt.status = succeeded
        ? "client_login_password_filled"
        : "client_login_password_fill_failed"
    receipt.reason = succeeded
        ? "trade password filled and CAPTCHA focused; login was not pressed"
        : "password fill, CAPTCHA focus or final unblocked login binding was not proven; login was not pressed"
    receipt.action = ActionResult(
        attempted: true,
        succeeded: succeeded,
        requiresUserInput: succeeded,
        confirmPressed: false,
        confirmationMode: "manual_captcha",
        unlockPathProven: false
    )
    return receipt
}

// A stale login-success message can intercept a targeted Return intended for
// the unlock form. Only this account-bound informational notice may be closed;
// unknown dialogs, password errors and transaction confirmations stay blocked.
private func dismissLoginSuccessNotice(_ observation: Observation, expected: String, allowDismiss: Bool = true,
                                      allowStalePasswordError: Bool = false,
                                      allowClientPasswordRequiredNotice: Bool = false,
                                      allowLoginSuccessNotice: Bool = true,
                                      allowUnlockPasswordRequiredNotice: Bool = false,
                                      clearedResetLoginWindow: AXUIElement? = nil) -> (Bool, Bool, String) {
    guard let app = observation.applicationElement else { return (false, false, "application_unavailable") }
    let windows = attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? []
    let visibleRows = CGWindowListCopyWindowInfo(.optionOnScreenOnly, kCGNullWindowID)
        as? [[String: Any]] ?? []
    let visibleBounds = visibleRows.compactMap { row -> Bounds? in
        guard (row[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == observation.runningApplication?.processIdentifier,
              let raw = row[kCGWindowBounds as String] as? [String: Any],
              let x = (raw["X"] as? NSNumber)?.doubleValue, let y = (raw["Y"] as? NSNumber)?.doubleValue,
              let width = (raw["Width"] as? NSNumber)?.doubleValue, let height = (raw["Height"] as? NSNumber)?.doubleValue else { return nil }
        return Bounds(x: x, y: y, width: width, height: height)
    }
    func visible(_ area: Bounds) -> Bool {
        visibleBounds.contains { abs($0.x - area.x) <= 1 && abs($0.y - area.y) <= 1
            && abs($0.width - area.width) <= 1 && abs($0.height - area.height) <= 1 }
    }
    let primaryVisible = observation.primaryWindow.flatMap { bounds(of: $0) }.map(visible) == true
    func noticeSurfaces(_ roots: [AXUIElement]) -> [AXUIElement] {
        var surfaces = roots
        func sheets(_ node: AXUIElement, _ depth: Int) {
            guard depth < 4, surfaces.count < 50 else { return }
            for child in attribute(node, kAXChildrenAttribute) as? [AXUIElement] ?? [] {
                if stringAttribute(child, kAXRoleAttribute) == "AXSheet",
                   !surfaces.contains(where: { CFEqual($0, child) }) { surfaces.append(child) }
                sheets(child, depth + 1)
            }
        }
        for root in roots { sheets(root, 0) }
        return surfaces
    }
    var notices: [(AXUIElement, AXUIElement)] = []
    for window in noticeSurfaces(windows) {
        if let cleared = clearedResetLoginWindow, CFEqual(window, cleared) { continue }
        if let primary = observation.primaryWindow, CFEqual(window, primary) { continue }
        let title = stringAttribute(window, kAXTitleAttribute)
        if title == "通达信键盘精灵" { continue }
        var texts = Set<String>()
        var count = 0
        var buttonSubroles: [String] = []
        var noticeButtons: [AXUIElement] = []
        var otherControl = false
        func walk(_ element: AXUIElement, _ depth: Int) {
            guard depth <= 12, count < 200 else { return }
            count += 1
            let role = stringAttribute(element, kAXRoleAttribute)
            if role == "AXButton" {
                buttonSubroles.append(stringAttribute(element, kAXSubroleAttribute))
                if ["确定", "确认", "OK"].contains(stringAttribute(element, kAXTitleAttribute)) {
                    noticeButtons.append(element)
                }
            }
            if ["AXTextField", "AXComboBox", "AXCheckBox", "AXRadioButton", "AXWebArea"].contains(role) { otherControl = true }
            if ["AXStaticText", "AXText", "AXHeading"].contains(stringAttribute(element, kAXRoleAttribute)) {
                for key in [kAXTitleAttribute, kAXValueAttribute, kAXDescriptionAttribute] {
                    let text = stringAttribute(element, key).trimmingCharacters(in: .whitespacesAndNewlines)
                    if !text.isEmpty { texts.insert(text) }
                }
            }
            for child in attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? [] {
                walk(child, depth + 1)
            }
        }
        walk(window, 0)
        // AppKit also exposes the three traffic-light titlebar controls as a
        // separate onscreen Window. Bind its exact controls and parent geometry;
        // it is frame chrome, not a secondary transaction/authentication dialog.
        if title == "Window", texts.isEmpty, !otherControl,
           buttonSubroles.count == 3, count == 4,
           Set(buttonSubroles) == Set(["AXCloseButton", "AXMinimizeButton", "AXZoomButton"]),
           let area = bounds(of: window), let parent = observation.primaryWindow.flatMap({ bounds(of: $0) }),
           area.width <= 100, area.height <= 30, area.x >= parent.x, area.y >= parent.y,
           area.x + area.width <= parent.x + 100, area.y + area.height <= parent.y + 40,
           primaryVisible { continue }
        if title == "Window", texts.isEmpty, !otherControl, buttonSubroles == [""],
           let area = bounds(of: window), area.width <= 100, area.height <= 30 {
            let primary = observation.primaryWindow
            let frameControls = [primary.flatMap { elementAttribute($0, kAXCloseButtonAttribute) },
                primary.flatMap { elementAttribute($0, kAXMinimizeButtonAttribute) },
                primary.flatMap { elementAttribute($0, kAXZoomButtonAttribute)
                    ?? elementAttribute($0, "AXFullScreenButton") }]
                .compactMap { $0 }.compactMap { bounds(of: $0) }
            let frameParents = windows.compactMap { candidate -> Bounds? in
                guard !CFEqual(candidate, window), let parent = bounds(of: candidate),
                      visible(parent), abs(area.x - parent.x - 10) <= 1,
                      ([4.0, 7.0] as [Double]).contains(where: { abs(area.y - parent.y - $0) <= 1 }),
                      abs(area.width - 66) <= 1, abs(area.height - 20) <= 1,
                      area.x + area.width <= parent.x + 100,
                      area.y + area.height <= parent.y + 40 else { return nil }
                return parent
            }
            if (primaryVisible && frameControls.count == 3 && frameControls.allSatisfy({
                $0.x >= area.x - 1 && $0.y >= area.y - 1
                    && $0.x + $0.width <= area.x + area.width + 1
                    && $0.y + $0.height <= area.y + area.height + 1
            })) || (count == 2 && frameParents.count == 1) {
                // The anonymous traffic-light frame can belong to the visible
                // account-bound message center, not only the primary window.
                // Other windows are still inspected and must match separately.
                continue
            }
        }
        let messageCenter = title == "消息中心" || texts.contains("消息中心")
        let normalizedTexts = texts.map { $0.replacingOccurrences(of: " ", with: "") }
        let staleError = allowStalePasswordError
            && normalizedTexts.contains(where: { $0.hasSuffix("用户名或密码错误") })
            && normalizedTexts.allSatisfy {
                ["用户名或密码错误", "方正证券网上交易用户名或密码错误", "方正证券网上交易", "确定"].contains($0)
            }
        let missingClientInput = allowClientPasswordRequiredNotice
            && normalizedTexts.contains(where: { $0 == "请输入交易密码!" || $0 == "方正证券网上交易请输入交易密码!" })
            && normalizedTexts.allSatisfy {
                ["请输入交易密码!", "方正证券网上交易请输入交易密码!", "方正证券网上交易", "确定"].contains($0)
            }
        let missingUnlockInput = allowUnlockPasswordRequiredNotice
            && normalizedTexts.contains(where: { $0 == "请输入交易密码解锁!" || $0 == "提示请输入交易密码解锁!" })
            && normalizedTexts.allSatisfy {
                ["请输入交易密码解锁!", "提示请输入交易密码解锁!", "提示", "确定"].contains($0)
            }
        let knownShape = ((staleError || missingClientInput)
            && stringAttribute(window, kAXRoleAttribute) == "AXSheet")
            || (missingUnlockInput && stringAttribute(window, kAXRoleAttribute) == "AXWindow"
                && stringAttribute(window, kAXSubroleAttribute) == "AXDialog")
        let expectedButton = missingUnlockInput ? "action-button--998" : "action-button-1"
        if knownShape, !otherControl,
           noticeButtons.count == 1, buttonSubroles.count == 1,
           stringAttribute(window, kAXDescriptionAttribute) == "alert",
           stringAttribute(noticeButtons[0], kAXIdentifierAttribute) == expectedButton,
           !missingUnlockInput || stringAttribute(noticeButtons[0], kAXTitleAttribute) == "确定",
           primaryVisible, let area = bounds(of: window),
           let parent = observation.primaryWindow.flatMap({ bounds(of: $0) }),
           area.x >= parent.x, area.y >= parent.y,
           area.x + area.width <= parent.x + parent.width,
           area.y + area.height <= parent.y + parent.height {
            notices.append((window, noticeButtons[0]))
            continue
        }
        let bodies = texts.filter { $0.range(of: #"^\d{8,20}\s+.{1,40}的交易已重新登录成功[!！]$"#, options: .regularExpression) != nil }
        let allowed = texts.allSatisfy { text in
            text == "消息中心" || bodies.contains(text)
                || text.range(of: #"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}$"#, options: .regularExpression) != nil
                || text.range(of: #"^\d{1,4}/\d{1,4}$"#, options: .regularExpression) != nil
        }
        guard allowLoginSuccessNotice, messageCenter, bodies.count == 1, allowed,
              maskedFingerprint(in: bodies.first!) == expected,
              let close = elementAttribute(window, kAXCloseButtonAttribute),
              stringAttribute(close, kAXRoleAttribute) == "AXButton" else {
            let titleKind = title.replacingOccurrences(of: #"\d{8,20}"#, with: "masked_account", options: .regularExpression)
            let area = bounds(of: window)
            let visibleGeometry = visibleBounds.map { "\($0.x),\($0.y),\($0.width),\($0.height)" }.joined(separator: ";")
            return (false, false, "secondary_window_unrecognized:role=\(stringAttribute(window, kAXRoleAttribute)):subrole=\(stringAttribute(window, kAXSubroleAttribute)):description_alert=\(stringAttribute(window, kAXDescriptionAttribute) == "alert"):title=\(titleKind):body=\(bodies.count):texts=\(texts.count):nodes=\(count):buttons=\(buttonSubroles):other_control=\(otherControl):bounds=\(area?.x ?? -1),\(area?.y ?? -1),\(area?.width ?? -1),\(area?.height ?? -1):primary_visible=\(primaryVisible):onscreen=\(visibleGeometry)")
        }
        notices.append((window, close))
    }
    guard !notices.isEmpty else { return (true, false, "clear") }
    guard allowDismiss else { return (false, false, "notice_appeared_before_confirmation") }
    guard notices.count == 1,
          AXUIElementPerformAction(notices[0].1, kAXPressAction as CFString) == .success else {
        return (false, false, "notice_close_unproven")
    }
    let deadline = Date().addingTimeInterval(1)
    while Date() < deadline {
        let current = noticeSurfaces(attribute(app, kAXWindowsAttribute) as? [AXUIElement] ?? [])
        if !current.contains(where: { CFEqual($0, notices[0].0) }) { return (true, true, "known_notice_dismissed") }
        Thread.sleep(forTimeInterval: 0.05)
    }
    return (false, false, "notice_still_present")
}

private func checkDialogs(arguments: [String]) -> Receipt {
    let observation = observe(command: "probe")
    var receipt = observation.receipt
    receipt.command = "check-dialogs"
    let expected = option("--expected-fingerprint", in: arguments)
    guard validFingerprint(expected), receipt.tradeAccountFingerprint == expected,
          receipt.tradeAccountFingerprintCount == 1 else {
        receipt.status = "trade_account_binding_unproven"
        return receipt
    }
    let result = dismissLoginSuccessNotice(observation, expected: expected)
    receipt.status = result.0 ? "dialogs_clear" : "dialogs_blocked"
    receipt.reason = result.2
    receipt.loginNoticeDismissed = result.1
    return receipt
}

private func secureFieldIsFocused(_ observation: Observation) -> Bool {
    guard observation.secureFields.count == 1, let app = observation.applicationElement,
          let focused = elementAttribute(app, kAXFocusedUIElementAttribute) else { return false }
    return CFEqual(focused, observation.secureFields[0])
}

private func unlockSnapshot(_ observation: Observation, phase: String, started: DispatchTime,
                            expected: String = "") -> UnlockSnapshot {
    let receipt = observation.receipt
    return UnlockSnapshot(phase: phase, elapsedMs: milliseconds(since: started),
        surfaceState: receipt.surfaceState, appActive: receipt.appActive, windowCount: receipt.windowCount,
        windowBounds: observation.primaryWindow.flatMap { bounds(of: $0) },
        secureFieldBounds: observation.secureFields.count == 1 ? bounds(of: observation.secureFields[0]) : nil,
        secureFieldFocused: secureFieldIsFocused(observation),
        accountBound: validFingerprint(expected) && receipt.tradeAccountFingerprint == expected
            && receipt.tradeAccountFingerprintCount == 1)
}

private func sameUnlockTarget(_ initial: Observation, _ current: Observation, expected: String) -> Bool {
    guard current.receipt.surfaceState == "authentication_required", current.secureFields.count == 1,
          initial.secureFields.count == 1, let firstWindow = initial.primaryWindow,
          let currentWindow = current.primaryWindow else { return false }
    return current.receipt.appRunning && !current.receipt.screenLocked && current.receipt.accessibilityTrusted
        && current.receipt.unlockFailureCategory == nil
        && current.receipt.tradeAccountFingerprint == expected && current.receipt.tradeAccountFingerprintCount == 1
        && current.runningApplication?.processIdentifier == initial.runningApplication?.processIdentifier
        && CFEqual(firstWindow, currentWindow) && CFEqual(initial.secureFields[0], current.secureFields[0])
}

private func unlockReady(_ observation: Observation, expected: String, pid: pid_t?) -> Bool {
    let receipt = observation.receipt
    return ["trade_ready", "query_only"].contains(receipt.surfaceState)
        && receipt.appRunning && !receipt.screenLocked && receipt.accessibilityTrusted
        && receipt.secureFieldCount == 0 && receipt.unlockFailureCategory == nil
        && receipt.tradeAccountFingerprint == expected && receipt.tradeAccountFingerprintCount == 1
        && pid != nil && observation.runningApplication?.processIdentifier == pid
}

private func unlockFromStandardInput(arguments: [String]) -> Receipt {
    let started = DispatchTime.now()
    var evidence = UnlockEvidence(attemptId: UUID().uuidString.lowercased())
    func run() -> Receipt {
        var initial = observe(command: "unlock-stdin")
        evidence.snapshots.append(unlockSnapshot(initial, phase: "preflight", started: started))
        var receipt = initial.receipt
        receipt.action = ActionResult(attempted: false, succeeded: false, requiresUserInput: false,
                                     confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
        let expectedFingerprint = option("--expected-fingerprint", in: arguments)
        guard arguments.contains("--allow-stdin-secret") else {
            receipt.status = "unlock_not_explicitly_enabled"
            receipt.reason = "--allow-stdin-secret is required"
            return receipt
        }
        guard validFingerprint(expectedFingerprint),
              receipt.tradeAccountFingerprint == expectedFingerprint,
              receipt.tradeAccountFingerprintCount == 1 else {
            receipt.status = "trade_account_binding_unproven"
            receipt.reason = "unique page and caller trade-account fingerprints did not match"
            return receipt
        }
        guard receipt.surfaceState == "authentication_required",
              initial.secureFields.count == 1 else {
            receipt.status = "unlock_surface_unproven"
            receipt.reason = "a unique secure field was not proven"
            return receipt
        }
        let stalePasswordError = receipt.unlockFailureCategory == "trade_password_incorrect"
        if receipt.unlockFailureCategory != nil && !stalePasswordError {
            receipt.status = "unlock_error_alert_pending"
            receipt.reason = "a prior broker password error alert must be acknowledged before another attempt"
            return receipt
        }
        evidence.stage = "overlay_check"
        let beforeNotice = initial
        let notice = dismissLoginSuccessNotice(initial, expected: expectedFingerprint,
                                              allowStalePasswordError: stalePasswordError,
                                              allowUnlockPasswordRequiredNotice: true)
        guard notice.0 else {
            receipt.status = "unlock_overlay_unproven"
            receipt.reason = notice.2
            receipt.action = ActionResult(attempted: false, succeeded: false, requiresUserInput: false,
                                         confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
            return receipt
        }
        if notice.1 {
            initial = observe(command: "unlock-stdin")
            receipt = initial.receipt
            receipt.action = ActionResult(attempted: false, succeeded: false, requiresUserInput: false,
                                         confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
            receipt.loginNoticeDismissed = !stalePasswordError
            receipt.staleAuthErrorDismissed = stalePasswordError
            evidence.snapshots.append(unlockSnapshot(initial,
                phase: stalePasswordError ? "stale_password_alert_cleared" : "login_notice_cleared", started: started,
                expected: expectedFingerprint))
            guard receipt.tradeAccountFingerprint == expectedFingerprint,
                  receipt.tradeAccountFingerprintCount == 1,
                  receipt.surfaceState == "authentication_required",
                  initial.secureFields.count == 1,
                  receipt.unlockFailureCategory == nil,
                  sameUnlockTarget(beforeNotice, initial, expected: expectedFingerprint) else {
                receipt.status = "unlock_surface_unproven"
                receipt.reason = "fresh account-bound unlock surface after notice dismissal was not proven"
                return receipt
            }
        }
        let semanticConfirm = initial.confirmButtons.count == 1
            ? initial.confirmButtons[0]
            : nil
        let guardedConfirm = guardedUnlockConfirmPoint(
            field: bounds(of: initial.secureFields[0]),
            window: receipt.windowBounds
        )
        let geometryConfirm = guardedUnlockConfirmButton(
            window: initial.primaryWindow, point: guardedConfirm
        )
        guard semanticConfirm != nil || guardedConfirm != nil else {
            receipt.status = "unlock_confirmation_unproven"
            receipt.reason = "neither a semantic nor guarded coordinate confirmation was proven"
            return receipt
        }
        // Prove the targeted Return recipient before receiving or setting a secret.
        // AXSet success can precede an asynchronous focus change.
        let axConfirm = semanticConfirm ?? geometryConfirm
        if axConfirm == nil {
            evidence.stage = "focus_target"
            guard AXUIElementSetAttributeValue(initial.secureFields[0], kAXFocusedAttribute as CFString,
                                              kCFBooleanTrue) == .success else {
                receipt.status = "unlock_focus_unproven"
                receipt.reason = "secure-field focus could not be requested"
                return receipt
            }
            let focusDeadline = Date().addingTimeInterval(0.5)
            while !secureFieldIsFocused(initial), Date() < focusDeadline {
                evidence.focusPolls += 1
                Thread.sleep(forTimeInterval: 0.05)
            }
            guard secureFieldIsFocused(initial) else {
                receipt.status = "unlock_focus_unproven"
                receipt.reason = "process-targeted Return recipient was not proven"
                return receipt
            }
        }
        evidence.stage = "stdin_receive"
        guard let secret = readStandardInputSecret() else {
            receipt.status = "trade_password_input_invalid"
            receipt.reason = "stdin secret was empty, too long, or not UTF-8"
            return receipt
        }

        // AXPress or a process-targeted Return can submit without foregrounding
        // Founder. Keep the user's keyboard in its current app while replacing
        // the secure field through AX; typing in Codex must not append to it.
        evidence.stage = "keyboard_guard"
        if initial.runningApplication?.isActive == true {
            let quietDeadline = Date().addingTimeInterval(2)
            while !keyboardQuietForUnlock() && Date() < quietDeadline {
                Thread.sleep(forTimeInterval: 0.05)
            }
            guard keyboardQuietForUnlock() else {
                receipt.status = "unlock_keyboard_or_focus_busy"
                receipt.reason = "Founder has keyboard focus while the user is typing"
                return receipt
            }
        }

        receipt.action = ActionResult(attempted: true, succeeded: false, requiresUserInput: false,
                                     confirmPressed: false, confirmationMode: "none", unlockPathProven: false)
        evidence.stage = "clear_field"
        let clearResult = AXUIElementSetAttributeValue(
            initial.secureFields[0],
            kAXValueAttribute as CFString,
            "" as CFTypeRef
        )
        let clearProven = clearResult == .success
            && (attribute(initial.secureFields[0], kAXValueAttribute) as? String) == ""
        guard clearProven else {
            receipt.status = "trade_password_clear_failed"
            receipt.reason = "secure field could not be proven empty before password replacement"
            receipt.secureFieldClearedBeforeSet = false
            receipt.action = ActionResult(
                attempted: true,
                succeeded: false,
                requiresUserInput: false,
                confirmPressed: false,
                confirmationMode: "none",
                unlockPathProven: false
            )
            return receipt
        }

        evidence.stage = "set_field"
        let setResult = AXUIElementSetAttributeValue(
            initial.secureFields[0],
            kAXValueAttribute as CFString,
            secret as CFTypeRef
        )
        guard setResult == .success else {
            receipt.status = "trade_password_set_failed"
            receipt.reason = "secure-field value or focus could not be set"
            receipt.action = ActionResult(
                attempted: true,
                succeeded: false,
                requiresUserInput: false,
                confirmPressed: false,
                confirmationMode: "none",
                unlockPathProven: false
            )
            return receipt
        }

        evidence.stage = "preconfirm_readback"
        let current = observe(command: "probe")
        evidence.snapshots.append(unlockSnapshot(current, phase: "preconfirm", started: started,
                                               expected: expectedFingerprint))
        let targetProven = sameUnlockTarget(initial, current, expected: expectedFingerprint)
            && dismissLoginSuccessNotice(current, expected: expectedFingerprint, allowDismiss: false).0
            && (axConfirm != nil || secureFieldIsFocused(current))
            && (current.runningApplication?.isActive != true || keyboardQuietForUnlock())
        guard targetProven else {
            // A changed window/focus never receives Return or AXPress. Erase the
            // field we populated; uncertain erasure stays fenced, without logging it.
            let cleared = AXUIElementSetAttributeValue(initial.secureFields[0], kAXValueAttribute as CFString,
                                                       "" as CFTypeRef) == .success
                && (attribute(initial.secureFields[0], kAXValueAttribute) as? String) == ""
            receipt.status = "unlock_target_changed"
            receipt.reason = "window, account, modal, keyboard or secure focus changed before confirmation"
            receipt.secureFieldClearedBeforeSet = clearProven
            evidence.stage = cleared ? "target_changed_field_erased" : "target_changed_erasure_unproven"
            return receipt
        }

        evidence.stage = "confirm_once"
        let confirmationMode: String
        let confirmSucceeded: Bool
        if let axConfirm {
            confirmationMode = semanticConfirm != nil ? "semantic" : "guarded_ax_button"
            confirmSucceeded = AXUIElementPerformAction(
                axConfirm,
                kAXPressAction as CFString
            ) == .success
        } else if guardedConfirm != nil, let running = initial.runningApplication {
            // The unique secure field and bounded confirm geometry prove the
            // unlock form. A process-targeted Return avoids global keyboard focus
            // and multi-display coordinate uncertainty.
            confirmationMode = "secure_field_targeted_return"
            if !running.isActive || keyboardQuietForUnlock() {
                confirmSucceeded = postSingleReturnKey(to: running.processIdentifier)
            } else {
                _ = AXUIElementSetAttributeValue(
                    initial.secureFields[0], kAXValueAttribute as CFString,
                    "" as CFTypeRef
                )
                receipt.status = "unlock_keyboard_or_focus_busy"
                receipt.reason = "password field was cleared after keyboard or focus changed before confirmation"
                receipt.secureFieldClearedBeforeSet = true
                return receipt
            }
        } else {
            confirmationMode = "none"
            confirmSucceeded = false
        }
        guard confirmSucceeded else {
            receipt.status = "unlock_confirm_failed"
            receipt.reason = "the single guarded unlock confirmation could not be pressed"
            receipt.action = ActionResult(
                attempted: true,
                succeeded: false,
                requiresUserInput: false,
                confirmPressed: false,
                confirmationMode: confirmationMode,
                unlockPathProven: false
            )
            return receipt
        }

        evidence.stage = "readiness_readback"
        let deadline = Date().addingTimeInterval(3)
        var final = observe(command: "probe")
        evidence.readinessPolls = 1
        while Date() < deadline,
              !unlockReady(final, expected: expectedFingerprint, pid: initial.runningApplication?.processIdentifier),
              final.receipt.unlockFailureCategory == nil {
            Thread.sleep(forTimeInterval: 0.10)
            final = observe(command: "probe")
            evidence.readinessPolls += 1
        }
        evidence.snapshots.append(unlockSnapshot(final, phase: "readiness", started: started,
                                               expected: expectedFingerprint))
        var result = final.receipt
        result.loginNoticeDismissed = notice.1 && !stalePasswordError
        result.staleAuthErrorDismissed = notice.1 && stalePasswordError
        result.secureFieldClearedBeforeSet = true
        let proven = unlockReady(final, expected: expectedFingerprint, pid: initial.runningApplication?.processIdentifier)
        result.status = proven ? "unlocked" : "unlock_unproven"
        result.reason = proven
            ? "single confirmation produced an account-bound trade or query surface"
            : "single confirmation was pressed but native readiness was not proven; do not retry automatically"
        result.action = ActionResult(
            attempted: true,
            succeeded: proven,
            requiresUserInput: false,
            confirmPressed: true,
            confirmationMode: confirmationMode,
            unlockPathProven: proven
        )
        evidence.stage = proven ? "ready" : "readiness_unproven"
        return result
    }
    var result = run()
    evidence.totalMs = milliseconds(since: started)
    result.unlockEvidence = evidence
    return result
}

private func authenticationTestCommandAllowed(_ command: String) -> Bool {
    return Set(["probe", "version", "check-dialogs", "focus-unlock",
        "terminate-rejected-session", "unlock-stdin", "fill-client-login-stdin",
        "read-query", "open-order-surface", "open-query-surface"]).contains(command)
}

let arguments = Array(CommandLine.arguments.dropFirst())
if ProcessInfo.processInfo.environment["XIAOCAO_APP_AUTHENTICATION_TEST"] == "1",
   !authenticationTestCommandAllowed(arguments.first ?? "") {
    fputs("AUTHENTICATION_TEST_ORDER_ACTION_FORBIDDEN\n", stderr)
    exit(2)
}
if arguments.first == "self-test-price-policy" {
    let cases: [([String?], Int?)] = [
        (["0.5500", "0.，5500"], 0),
        ([nil, "0.5500"], 1),
        (["0.，5500", "0,5500"], 1),
        (["137.3300", "137,3300"], 0),
        (["0.5500", "0.55000000"], 0),
        (["0.5500", "0.6500"], nil),
        (["137.3300", "17.3300"], nil),
        (["0.，5500", nil], nil),
    ]
    let diagnostic = unlockFailureDiagnostic(
        "交易密码输入错误,请重新输入(您还有4次尝试机会)!"
    )
    let passed = cases.allSatisfy {
        uniqueOrderPriceCandidateIndex($0.0) == $0.1
    } && diagnostic.0 == "trade_password_incorrect" && diagnostic.1 == 4
    let receipt = emptyReceipt(
        command: "self-test-price-policy",
        status: passed ? "self_test_passed" : "self_test_failed",
        reason: "pure OCR candidate and unlock diagnostic policy checks"
    )
    emit(receipt)
    exit(passed ? 0 : 1)
}
guard let command = arguments.first else {
    var receipt = emptyReceipt(
        command: "invalid",
        status: "invalid_arguments",
        reason: "expected version, parse-query-summary-stdin, probe, focus-unlock, fill-client-login-stdin, unlock-stdin, prepare-order, submit-prepared-order, probe-cancel-selection, cancel-order, read-query, open-order-surface, open-query-surface, or open-cancel-surface"
    )
    receipt.accessibilityTrusted = false
    emit(receipt)
    exit(2)
}

switch command {
case "version":
    var receipt = emptyReceipt(command: "version", status: "ok", reason: "helper available")
    receipt.accessibilityTrusted = AXIsProcessTrusted()
    emit(receipt)
case "compare-position-cells-stdin":
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard data.count <= 131_072,
          let cases = try? JSONDecoder().decode([[String: String]].self, from: data),
          let encoded = try? JSONEncoder().encode(cases.map {
              matchingPositionCellNumbers($0["original"] ?? "", $0["recovered"] ?? "", title: $0["title"] ?? "")
          }) else { exit(2) }
    FileHandle.standardOutput.write(encoded)
    FileHandle.standardOutput.write(Data("\n".utf8))
case "parse-query-summary-stdin":
    let data = FileHandle.standardInput.readDataToEndOfFile()
    guard data.count <= 131_072,
          let tokens = try? JSONDecoder().decode([OCRToken].self, from: data),
          let encoded = try? JSONEncoder().encode(querySummaryValues(tokens)) else {
        fputs("invalid summary token payload\n", stderr)
        exit(2)
    }
    FileHandle.standardOutput.write(encoded)
    FileHandle.standardOutput.write(Data("\n".utf8))
case "probe":
    emit(observe(command: command, auditTables: arguments.contains("--table-audit")).receipt)
case "check-dialogs":
    emit(checkDialogs(arguments: arguments))
case "terminate-rejected-session":
    emit(terminateRejectedSession(arguments: arguments))
case "focus-unlock":
    emit(focusUnlock())
case "fill-client-login-stdin":
    emit(fillClientLoginFromStandardInput(arguments: arguments))
case "unlock-stdin":
    emit(unlockFromStandardInput(arguments: arguments))
case "prepare-order":
    emit(prepareOrder(arguments: arguments))
case "submit-prepared-order":
    emit(submitPreparedOrder(arguments: arguments))
case "probe-submit-rejection":
    emit(pendingClosedServerRejection(arguments: arguments, acknowledge: false))
case "acknowledge-submit-rejection":
    guard arguments.contains("--allow-rejection-acknowledgment") else { exit(2) }
    emit(pendingClosedServerRejection(arguments: arguments, acknowledge: true))
case "probe-pending-order-confirmation":
    emit(pendingOrderConfirmation(arguments: arguments, pressConfirmation: false))
case "confirm-pending-order":
    emit(pendingOrderConfirmation(arguments: arguments, pressConfirmation: true))
case "probe-cancel-selection":
    emit(performCancel(arguments: arguments, selectionProbeOnly: true))
case "cancel-order":
    emit(performCancel(arguments: arguments, selectionProbeOnly: false))
case "read-query":
    emit(readQuery(arguments: arguments))
case "open-order-surface":
    emit(openOrderSurface(arguments: arguments))
case "open-query-surface":
    emit(openQuerySurface(arguments: arguments))
case "open-cancel-surface":
    emit(openCancelSurface(arguments: arguments))
default:
    var receipt = emptyReceipt(
        command: command,
        status: "invalid_arguments",
        reason: "unknown command"
    )
    receipt.accessibilityTrusted = false
    emit(receipt)
    exit(2)
}
