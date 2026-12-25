import AppKit

final class DragInfo: NSObject, NSDraggingInfo {
    var draggingDestinationWindow: NSWindow? { nil }
    var draggingSourceOperationMask: NSDragOperation { .copy }
    var draggingLocation: NSPoint { .zero }
    var draggedImageLocation: NSPoint { .zero }
    var draggedImage: NSImage? { nil }
    let draggingPasteboard: NSPasteboard
    var draggingSource: Any? { nil }
    var draggingSequenceNumber: Int { 1 }
    var draggingFormation: NSDraggingFormation = .none
    var animatesToDestination = false
    var numberOfValidItemsForDrop = 0
    var springLoadingHighlight: NSSpringLoadingHighlight { .none }
    init(_ board: NSPasteboard) { draggingPasteboard = board }
    func slideDraggedImage(to screenPoint: NSPoint) {}
    override func namesOfPromisedFilesDropped(atDestination dropDestination: URL) -> [String]? { nil }
    func resetSpringLoading() {}
    func enumerateDraggingItems(options: NSDraggingItemEnumerationOptions = [], for view: NSView?, classes classArray: [AnyClass], searchOptions: [NSPasteboard.ReadingOptionKey: Any], using block: (NSDraggingItem, Int, UnsafeMutablePointer<ObjCBool>) -> Void) {}
}

let application = NSApplication.shared
let board = NSPasteboard.withUniqueName()
defer { board.releaseGlobally() }
let urls = [URL(fileURLWithPath: "/tmp/日本語 資料.pdf"), URL(fileURLWithPath: "/tmp/PDF folder", isDirectory: true)]
board.writeObjects(urls.map { $0 as NSURL })
let info = DragInfo(board)
let view = DropView(frame: NSRect(x: 0, y: 0, width: 600, height: 100))
var received: [URL] = []
view.receive = { received = $0 }
precondition(view.draggingEntered(info) == .copy)
precondition(view.prepareForDragOperation(info))
precondition(view.performDragOperation(info))
precondition(received == urls)
print("Native D&D receiver: multiple PDF/folder URLs, Japanese names PASS")
view.busy = true
precondition(view.draggingEntered(info).isEmpty)
precondition(!view.prepareForDragOperation(info))
precondition(!view.performDragOperation(info))
print("Busy-state drop rejection PASS")
view.busy = false
board.clearContents(); board.setString("ordinary text", forType: .string)
precondition(view.draggingEntered(info).isEmpty)
print("Non-file drop rejection PASS")
let delegate = AppDelegate()
delegate.application(application, open: urls)
precondition(delegate.deferredURLs == urls)
print("App-icon open-event queue PASS")

// Exercise the actual controls without reading or replacing the user's preferences.
let suite = "local.pdfdroptools.tests.\(UUID().uuidString)"
let settings = UserDefaults(suiteName: suite)!
defer { settings.removePersistentDomain(forName: suite) }
let app = AppDelegate(defaults: settings)
app.buildWindow()
app.loadSettings()
app.refreshEnabled()
precondition(app.outputMode.itemTitles == ["元PDFと同じ場所に保存", "元PDFの場所に専用フォルダを作る", "指定したフォルダに保存"])
precondition(app.saveLocation == .beside && !app.chooseOutput.isEnabled)
precondition(app.suffix.stringValue == "_単頁" && app.suffix.placeholderString == "_単頁")
print("New installation defaults PASS")

settings.set(0, forKey: "outputMode")
settings.set("_split", forKey: "suffix")
app.loadSettings()
precondition(app.saveLocation == .beside && app.suffix.stringValue == "_単頁")
settings.set(1, forKey: "outputMode")
settings.set("/tmp/指定済み", forKey: "outputPath")
settings.set("_製本", forKey: "suffix")
app.loadSettings()
app.refreshEnabled()
precondition(app.saveLocation == .custom && app.chooseOutput.isEnabled)
precondition(app.outputPath.stringValue == "/tmp/指定済み" && app.suffix.stringValue == "_製本")
print("v1.0 default migration and custom settings PASS")

for (index, location) in app.locations.enumerated() {
    app.outputMode.selectItem(at: index)
    app.suffix.stringValue = "_split"
    app.settingsChanged()
    precondition(app.chooseOutput.isEnabled == (location == .custom))
    app.outputMode.selectItem(at: (index + 1) % app.locations.count)
    app.suffix.stringValue = ""
    app.loadSettings()
    precondition(app.saveLocation == location && app.suffix.stringValue == "_split")
}
print("All save destinations and a manually restored suffix persist PASS")

let root = app.window.contentView!
for size in [NSSize(width: 1060, height: 850), app.window.minSize] {
    app.window.setContentSize(size)
    root.layoutSubtreeIfNeeded()
    let label = app.versionLabel
    precondition(label.stringValue == "v\(app.version)" && root.bounds.contains(label.frame))
    precondition(root.bounds.maxX - label.frame.maxX < 32 && label.frame.minY < 14)
    precondition(label.frame.maxY < app.startButton.convert(app.startButton.bounds, to: root).minY)
}
print("Version label at bottom right, clear of the start button PASS")
