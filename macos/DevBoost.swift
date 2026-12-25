import Cocoa
import Darwin

private let appState = NSString(string: "~/Library/Application Support/DevBoost").expandingTildeInPath
private let logState = (appState as NSString).appendingPathComponent("logs")

// Native owners and tunnel workers do not import the Python journal.
// Emit structured lifecycle evidence to their existing stderr log instead.
private func nativeDiagnostic(_ event: String, _ details: [String: Any] = [:]) {
    var record: [String: Any] = [
        "event": event, "time": ISO8601DateFormatter().string(from: Date()),
        "pid": getpid(), "ppid": getppid()
    ]
    for (key, value) in details { record[key] = value }
    if let data = try? JSONSerialization.data(withJSONObject: record, options: [.sortedKeys]),
       let line = String(data: data, encoding: .utf8) {
        fputs("DevBoostDiagnostic " + line + "\n", stderr)
    }
}

private func acquireSingleInstanceLock() -> Bool {
    try? FileManager.default.createDirectory(atPath: appState, withIntermediateDirectories: true)
    let lockPath = (appState as NSString).appendingPathComponent("devboost-instance.lock")
    let descriptor = lockPath.withCString { open($0, O_CREAT | O_RDWR, S_IRUSR | S_IWUSR) }
    guard descriptor >= 0 else { return false }
    if flock(descriptor, LOCK_EX | LOCK_NB) == 0 {
        // Keep the descriptor open for the lifetime of this process. The
        // kernel releases the lock automatically when DevBoost exits.
        return true
    }
    close(descriptor)
    return false
}

@main
enum DevBoostMain {
    static func main() {
        let args = Array(CommandLine.arguments.dropFirst())
        let mode = args.first == "--tunnel" ? "tunnel" :
            (args.first == "sync-run" || args.first == "refresh-agents" ? "worker" : "dashboard")
        nativeDiagnostic("native_started", ["mode": mode])
        if args.first == "sync-run" || args.first == "refresh-agents" {
            exit(runWorker(executable: "/usr/bin/python3", arguments: ["-u", backendScript()] + args))
        }
        if args.first == "--tunnel" {
            exit(runWorker(executable: "/usr/bin/ssh", arguments: Array(args.dropFirst())))
        }
        guard acquireSingleInstanceLock() else {
            nativeDiagnostic("native_duplicate_instance")
            exit(0)
        }

        let app = NSApplication.shared
        app.setActivationPolicy(.accessory)
        let delegate = DevBoostApp()
        app.delegate = delegate
        withExtendedLifetime(delegate) {
            app.run()
        }
    }
}

final class DevBoostApp: NSObject, NSApplicationDelegate, NSMenuDelegate {
    private final class MenuToggleButton: NSButton {
        let menuIdentifier: String
        var agyGroup: String?

        init(
            identifier: String,
            title: String,
            selected: Bool,
            buttonType: NSButton.ButtonType = .switch
        ) {
            self.menuIdentifier = identifier
            super.init(frame: NSRect(x: 0, y: 0, width: 260, height: 22))
            setButtonType(buttonType)
            self.title = title
            state = selected ? .on : .off
            alignment = .left
            font = NSFont.menuFont(ofSize: 0)
            isBordered = false
            sizeToFit()
            frame.size.width = max(260, frame.size.width + 12)
            frame.size.height = 22
        }

        required init?(coder: NSCoder) {
            fatalError("init(coder:) has not been implemented")
        }
    }

    private struct UsageSource {
        let id: String
        let name: String
    }

    private static let selectedUsageAccountsKey = "devboost-menubar-usage-selection"
    private static let selectedUsageSourceKey = "devboost-menubar-usage-source"
    private let dashboardSessionToken = UUID().uuidString
    private var backend: Process?
    private var statusItem: NSStatusItem?
    private var menubarEnabled = true
    private var statusMenu: NSMenu?
    private var usageStatusMenuItem: NSMenuItem?
    private var usageTimer: Timer?
    private var usageSettingsTimer: Timer?
    private var usageStatusTimer: Timer?
    private var menubarTimer: Timer?
    private var interruptSource: DispatchSourceSignal?
    private var usageMenuNeedsRebuild = false
    private var usageMenuIsOpen = false
    private var usageIsLoading = false
    private var lastUsageGroupVisibility: [String: [String]] = [:]
    private var nextUsageRequestID = 0
    private var lastVisibilityChangeRequestID = 0
    private var lastUsageSyncAt: Date?
    private var selectedUsageAccountIDs: Set<String> = Set(
        UserDefaults.standard.stringArray(forKey: DevBoostApp.selectedUsageAccountsKey) ?? []
    )
    private var hasSavedUsageSelection: Bool = UserDefaults.standard.object(
        forKey: DevBoostApp.selectedUsageAccountsKey
    ) != nil
    private var selectedUsageSourceID: String? = UserDefaults.standard.string(
        forKey: DevBoostApp.selectedUsageSourceKey
    )
    private var usageSources: [UsageSource] = [UsageSource(id: "local", name: "This Mac")]

    func applicationDidFinishLaunching(_ notification: Notification) {
        signal(SIGINT, SIG_IGN)
        let source = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
        source.setEventHandler { NSApp.terminate(nil) }
        source.resume()
        interruptSource = source
        setupMenu()
        // Start the backend before the first request; the initial menu setup
        // previously raced the HTTP listener and could leave “Loading…” for a
        // full refresh interval.
        runCommand(pythonArguments: ["serve"] + Array(CommandLine.arguments.dropFirst()))
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0) { [weak self] in self?.refreshUsage() }
        // Account metadata can be edited in the dashboard at any time. Poll
        // the cached usage response frequently so menu headings pick up a
        // rename promptly; provider adapters still refresh on their own cadence.
        usageTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.refreshUsage() }
        usageSettingsTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            guard let self = self, self.lastUsageSyncAt != nil else { return }
            self.requestUsage(sourceID: self.selectedUsageSourceID ?? "local", force: false, cachedOnly: true)
        }
        let statusTimer = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.updateUsageMenuStatus() }
        RunLoop.main.add(statusTimer, forMode: .common)
        usageStatusTimer = statusTimer
        let menubarTimer = Timer(timeInterval: 1, repeats: true) { [weak self] _ in self?.refreshMenubarVisibility() }
        RunLoop.main.add(menubarTimer, forMode: .common)
        self.menubarTimer = menubarTimer
        refreshMenubarVisibility()
    }

    func applicationWillTerminate(_ notification: Notification) {
        usageTimer?.invalidate()
        usageSettingsTimer?.invalidate()
        usageStatusTimer?.invalidate()
        menubarTimer?.invalidate()
        backend?.terminate()
    }

    private func setupMenu() {
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem = item
        item.isVisible = true
        if let button = item.button {
            button.title = "DevBoost"
            button.alternateTitle = ""
            button.isHidden = false
            button.isEnabled = true
        }
        setStatusItemTitle("DevBoost")
        let menu = NSMenu()
        // Every row's enabled state is managed explicitly. AppKit's automatic
        // action validation can otherwise gray rows while an open menu refreshes.
        menu.autoenablesItems = false
        menu.minimumWidth = 240
        menu.addItem(withTitle: "Open Dashboard", action: #selector(openDashboard), keyEquivalent: "o")
        menu.addItem(NSMenuItem.separator())
        addUsageSourceItems(to: menu)
        menu.addItem(NSMenuItem.separator())
        let usageStatus = NSMenuItem(title: "Syncing usage…", action: nil, keyEquivalent: "")
        usageStatus.isEnabled = true
        usageStatusMenuItem = usageStatus
        menu.addItem(usageStatus)
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "Quit DevBoost", action: #selector(quit), keyEquivalent: "q")
        item.menu = menu
        statusMenu = menu
        menu.delegate = self
    }

    private func refreshMenubarVisibility() {
        let url = URL(string: "http://127.0.0.1:\(dashboardPort())/api/settings/menubar")!
        var request = URLRequest(url: url)
        request.setValue("devboost_session=\(dashboardSessionToken)", forHTTPHeaderField: "Cookie")
        URLSession.shared.dataTask(with: request) { [weak self] data, _, _ in
            guard let data = data,
                  let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let enabled = root["menubar_enabled"] as? Bool else { return }
            DispatchQueue.main.async {
                self?.menubarEnabled = enabled
                self?.statusItem?.isVisible = enabled
            }
        }.resume()
    }

    func menuWillOpen(_ menu: NSMenu) {
        // Opening the status menu is an explicit request to see current
        // quotas, so do not wait for the background one-minute refresh.
        usageMenuIsOpen = true
        setUsageMenuStatus("Syncing usage…")
        refreshUsage(force: true)
    }

    func menuDidClose(_ menu: NSMenu) {
        usageMenuIsOpen = false
        guard usageMenuNeedsRebuild else { return }
        // Apply the latest provider rows only after the menu is closed. This
        // avoids replacing visible NSMenuItems while AppKit is tracking them.
        requestUsage(sourceID: selectedUsageSourceID ?? "local", force: false, cachedOnly: true)
    }

    private func refreshUsage(force: Bool = false) {
        usageIsLoading = true
        updateUsageMenuStatus()
        let baseURL = "http://127.0.0.1:\(dashboardPort())"
        var activeRequest = URLRequest(url: URL(string: "\(baseURL)/api/servers/active")!)
        activeRequest.setValue("devboost_session=\(dashboardSessionToken)", forHTTPHeaderField: "Cookie")
        URLSession.shared.dataTask(with: activeRequest) { [weak self] data, _, _ in
            let root = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let remotes = (root?["servers"] as? [[String: Any]] ?? []).compactMap { server -> UsageSource? in
                guard let id = server["id"] as? String else { return nil }
                return UsageSource(id: id, name: server["name"] as? String ?? id)
            }
            let webActiveID = root?["active_server_id"] as? String
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.usageSources = [UsageSource(id: "local", name: "This Mac")] + remotes
                let validSelection = self.selectedUsageSourceID.flatMap { selected in
                    self.usageSources.contains(where: { $0.id == selected }) ? selected : nil
                }
                let sourceID = validSelection ?? webActiveID.flatMap { active in
                    self.usageSources.contains(where: { $0.id == active }) ? active : nil
                } ?? "local"
                self.selectedUsageSourceID = sourceID
                self.requestUsage(sourceID: sourceID, force: force)
            }
        }.resume()
    }

    private func requestUsage(sourceID: String, force: Bool, cachedOnly: Bool = false) {
        let baseURL = "http://127.0.0.1:\(dashboardPort())"
        var components = URLComponents(string: "\(baseURL)/api/usage")!
        var queryItems: [URLQueryItem] = []
        if sourceID != "local" { queryItems.append(URLQueryItem(name: "server", value: sourceID)) }
        if force { queryItems.append(URLQueryItem(name: "refresh", value: "1")) }
        if cachedOnly { queryItems.append(URLQueryItem(name: "cached_only", value: "1")) }
        components.queryItems = queryItems.isEmpty ? nil : queryItems
        requestUsage(url: components.url!, cachedOnly: cachedOnly)
    }

    private func requestUsage(url: URL, cachedOnly: Bool = false) {
        nextUsageRequestID += 1
        let requestID = nextUsageRequestID
        var request = URLRequest(url: url)
        request.setValue("devboost_session=\(dashboardSessionToken)", forHTTPHeaderField: "Cookie")
        URLSession.shared.dataTask(with: request) { [weak self] data, _, _ in
            guard let self = self else { return }
            let root = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                if !cachedOnly { self.usageIsLoading = false }
                if requestID < self.lastVisibilityChangeRequestID { return }
                guard let root = root,
                      let accounts = root["accounts"] as? [[String: Any]],
                      let snapshots = root["snapshots"] as? [String: Any],
                      let menu = self.statusMenu else {
                    self.updateUsageMenuStatus()
                    return
                }
                let visibility = Dictionary(uniqueKeysWithValues: accounts.compactMap { account -> (String, [String])? in
                    guard let id = account["id"] as? String else { return nil }
                    return (id, (account["hidden_menubar_groups"] as? [String] ?? [])
                        + ["__order__"] + (account["agy_group_order"] as? [String] ?? [])
                        + ["__title__"] + (account["menubar_title_groups"] as? [String] ?? [])
                        + ["__dropdown__", account["show_in_menubar_dropdown"] as? Bool == false ? "hidden" : "shown"])
                })
                if cachedOnly && visibility == self.lastUsageGroupVisibility && !self.usageMenuNeedsRebuild { return }
                if visibility != self.lastUsageGroupVisibility {
                    self.lastVisibilityChangeRequestID = requestID
                }
                self.lastUsageGroupVisibility = visibility
                // A new installation has no selection preference yet. Show
                // every enabled account in the compact menubar title so a
                // newly configured Claude account is not silently omitted.
                // Once the user toggles an account, the saved selection is
                // authoritative and explicit deselections are preserved.
                if !self.hasSavedUsageSelection {
                    let initialSelection = Set(accounts.compactMap { account in
                        ((account["enabled"] as? Bool) ?? true) ? account["id"] as? String : nil
                    })
                    if !initialSelection.isEmpty {
                        self.selectedUsageAccountIDs = initialSelection
                        self.hasSavedUsageSelection = true
                        UserDefaults.standard.set(Array(initialSelection).sorted(), forKey: DevBoostApp.selectedUsageAccountsKey)
                    }
                }
                if !cachedOnly {
                    self.lastUsageSyncAt = Date()
                    self.setUsageMenuStatus(self.usageSyncStatus())
                }
                self.setStatusItemTitle(self.menuBarUsageTitle(accounts: accounts, snapshots: snapshots))
                if self.usageMenuIsOpen {
                    self.usageMenuNeedsRebuild = true
                    return
                }
                self.usageMenuNeedsRebuild = false
                menu.removeAllItems()
                menu.minimumWidth = 240
                menu.addItem(withTitle: "Open Dashboard", action: #selector(DevBoostApp.openDashboard), keyEquivalent: "o")
                menu.addItem(NSMenuItem.separator())
                self.addUsageSourceItems(to: menu)
                menu.addItem(NSMenuItem.separator())
                let usageStatus = NSMenuItem(title: self.usageSyncStatus(), action: nil, keyEquivalent: "")
                usageStatus.isEnabled = true
                self.usageStatusMenuItem = usageStatus
                menu.addItem(usageStatus)
                menu.addItem(NSMenuItem.separator())
                // The backend returns accounts in the persisted quotas-page
                // order. Keep that order here so dragging a row also moves
                // its menu-bar section.
                let orderedAccounts = accounts.filter { account in
                    ((account["enabled"] as? Bool) ?? true) &&
                    (account["show_in_menubar_dropdown"] as? Bool != false) &&
                    self.snapshotHasData(snapshots[account["id"] as? String ?? ""] as? [String: Any])
                }
                if orderedAccounts.isEmpty {
                    menu.addItem(withTitle: "No usage data available", action: nil, keyEquivalent: "")
                } else {
                    for account in orderedAccounts {
                        let aid = account["id"] as? String ?? ""
                        let provider = account["provider"] as? String ?? "Provider"
                        let name = account["name"] as? String ?? provider
                        let snapshot = snapshots[aid] as? [String: Any]
                        let heading = self.usageAccountMenuItem(
                            id: aid,
                            title: "\(provider) · \(name)",
                            selected: self.selectedUsageAccountIDs.contains(aid)
                        )
                        menu.addItem(heading)
                        if self.snapshotHasData(snapshot) {
                            let quotas = snapshot?["quotas"] as? [[String: Any]] ?? []
                            let hiddenGroups = Set(account["hidden_menubar_groups"] as? [String] ?? [])
                            let titleGroups = Set(account["menubar_title_groups"] as? [String] ?? [])
                            var resetCount = 0
                            if provider.lowercased() == "codex" {
                                // Codex's available reset credits are distinct
                                // from its primary and secondary quota windows.
                                resetCount = max(0, (snapshot?["available_resets"] as? NSNumber)?.intValue ?? 0)
                            }
                            if self.isGroupedProvider(provider) {
                                let isGrok = provider.lowercased() == "grok"
                                let balances = snapshot?["balances"] as? [[String: Any]] ?? []
                                let credits = isGrok ? nil : balances.first { ($0["currency"] as? String) == "credits" }
                                let payg = isGrok ? balances.first { ($0["name"] as? String) == "PAYG" } : nil
                                var liveGroups: [String] = []
                                for quota in quotas {
                                    let rawName = quota["name"] as? String ?? ""
                                    let group = rawName.components(separatedBy: " · ").first ?? (isGrok ? "Weekly" : "Agy models")
                                    if !liveGroups.contains(group) { liveGroups.append(group) }
                                }
                                if credits != nil { liveGroups.append("Credits") }
                                if payg != nil { liveGroups.append("PAYG") }
                                let savedOrder = account["agy_group_order"] as? [String] ?? []
                                let orderedGroups = savedOrder.filter { liveGroups.contains($0) } + liveGroups.filter { !savedOrder.contains($0) }
                                for group in orderedGroups where !hiddenGroups.contains(group) {
                                    menu.addItem(self.agyTitleGroupMenuItem(accountID: aid, group: group,
                                        selected: titleGroups.contains(group)))
                                    if group == "Credits" {
                                        if let remaining = (credits?["remaining"] as? NSNumber)?.doubleValue {
                                            self.addIndentedItem(to: menu, title: "\(self.compactNumber(remaining)) credits left")
                                        }
                                    } else if group == "PAYG", let payg = payg {
                                        self.addIndentedItem(to: menu, title: self.grokPaygMenuText(payg))
                                    } else {
                                        for quota in quotas where (quota["name"] as? String ?? "").components(separatedBy: " · ").first == group {
                                            self.addQuotaRow(to: menu, quota: quota, provider: provider)
                                        }
                                    }
                                }
                            } else {
                                for quota in quotas {
                                    self.addQuotaRow(to: menu, quota: quota, provider: provider)
                                }
                                if provider.lowercased() == "deepseek" {
                                    let balances = snapshot?["balances"] as? [[String: Any]] ?? []
                                    for balance in balances {
                                        let currency = balance["currency"] as? String ?? "USD"
                                        if let remaining = (balance["remaining"] as? NSNumber)?.doubleValue {
                                            self.addIndentedItem(to: menu, title: "\(self.deepSeekBalanceNumber(remaining)) \(currency) left")
                                        } else if let spent = (balance["spent"] as? NSNumber)?.doubleValue {
                                            self.addIndentedItem(to: menu, title: "\(self.deepSeekBalanceNumber(spent)) \(currency) spent")
                                        }
                                    }
                                }
                            }
                            if provider.lowercased() == "codex", resetCount > 0 {
                                let noun = resetCount == 1 ? "reset" : "resets"
                                self.addIndentedItem(to: menu, title: "\(resetCount) \(noun) available")
                            }
                            if snapshot?["credits_unlimited"] as? Bool == true {
                                self.addIndentedItem(to: menu, title: "Credits: unlimited")
                            }
                        } else {
                            let message = snapshot?["message"] as? String ?? "Unavailable"
                            self.addIndentedItem(to: menu, title: message)
                        }
                        menu.addItem(NSMenuItem.separator())
                    }
                }
                self.resizeQuotaMenu(menu)
                menu.addItem(withTitle: "Quit DevBoost", action: #selector(DevBoostApp.quit), keyEquivalent: "q")
            }
        }.resume()
    }

    @objc private func toggleUsageAccount(_ sender: NSMenuItem) {
        guard let accountID = sender.representedObject as? String, !accountID.isEmpty else { return }
        toggleUsageAccount(id: accountID, sender: sender)
    }

    @objc private func toggleUsageAccountButton(_ sender: MenuToggleButton) {
        toggleUsageAccount(id: sender.menuIdentifier, sender: sender)
    }

    @objc private func toggleAgyTitleGroupButton(_ sender: MenuToggleButton) {
        guard let group = sender.agyGroup else { return }
        let selected = sender.state == .on
        var request = URLRequest(url: URL(string: "http://127.0.0.1:\(dashboardPort())/api/usage/accounts/menubar-title-group")!)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("devboost_session=\(dashboardSessionToken)", forHTTPHeaderField: "Cookie")
        request.httpBody = try? JSONSerialization.data(withJSONObject: [
            "id": sender.menuIdentifier, "group": group, "visible": selected
        ])
        URLSession.shared.dataTask(with: request) { [weak self, weak sender] data, response, _ in
            let ok = (response as? HTTPURLResponse)?.statusCode == 200 &&
                ((data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] })?["ok"] as? Bool == true)
            DispatchQueue.main.async {
                if !ok { sender?.state = selected ? .off : .on }
                self?.refreshUsage()
            }
        }.resume()
    }

    private func toggleUsageAccount(id accountID: String, sender: AnyObject) {
        if selectedUsageAccountIDs.contains(accountID) {
            selectedUsageAccountIDs.remove(accountID)
        } else {
            selectedUsageAccountIDs.insert(accountID)
        }
        UserDefaults.standard.set(Array(selectedUsageAccountIDs).sorted(), forKey: DevBoostApp.selectedUsageAccountsKey)
        hasSavedUsageSelection = true
        if let item = sender as? NSMenuItem {
            item.state = selectedUsageAccountIDs.contains(accountID) ? .on : .off
        } else if let button = sender as? MenuToggleButton {
            button.state = selectedUsageAccountIDs.contains(accountID) ? .on : .off
        }
        refreshUsage()
    }

    private func setStatusItemTitle(_ title: String) {
        statusItem?.isVisible = menubarEnabled
        guard let button = statusItem?.button else { return }
        button.isHidden = false
        button.isEnabled = true
        button.appearsDisabled = false
        button.alphaValue = 1
        button.title = title
        button.alternateTitle = ""
        statusItem?.length = NSStatusItem.variableLength
    }

    private func setUsageMenuStatus(_ title: String) {
        usageStatusMenuItem?.title = title
    }

    private func updateUsageMenuStatus() {
        guard usageStatusMenuItem != nil else { return }
        if usageIsLoading {
            let phase = Int(Date().timeIntervalSinceReferenceDate) % 3 + 1
            setUsageMenuStatus("Loading" + String(repeating: ".", count: phase))
        } else {
            setUsageMenuStatus(lastUsageSyncAt.map { _ in usageSyncStatus() } ?? "Syncing usage…")
        }
    }

    private func usageSyncStatus() -> String {
        guard let syncedAt = lastUsageSyncAt else { return "Syncing usage…" }
        let elapsed = max(0, Int(Date().timeIntervalSince(syncedAt)))
        if elapsed < 60 { return "Synced \(elapsed)s ago" }
        return "Synced \(elapsed / 60)m ago"
    }

    private func addIndentedItem(to menu: NSMenu, title: String, indentationLevel: Int = 1) {
        let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
        item.indentationLevel = indentationLevel
        // These entries are informational, but should use the normal menu
        // text color rather than the disabled gray used for section headings.
        item.isEnabled = true
        menu.addItem(item)
    }

    private func addQuotaRow(to menu: NSMenu, quota: [String: Any], provider: String) {
        let name = quotaMenuDetail(quota, provider: provider)
        guard let percent = quotaRemainingPercent(quota), let kind = quotaWindowKind(quota) else {
            addIndentedItem(to: menu, title: name)
            if let value = quotaMenuValue(quota) { addIndentedItem(to: menu, title: value, indentationLevel: 2) }
            return
        }
        let item = NSMenuItem()
        item.view = UsageBarView(
            remainingPercent: percent,
            kind: kind,
            resetDate: quotaResetDate(quota["reset_at"]),
            windowMinutes: (quota["window_minutes"] as? NSNumber)?.doubleValue
        )
        menu.addItem(item)
    }

    private func quotaWindowKind(_ quota: [String: Any]) -> UsageBarView.Kind? {
        if let minutes = (quota["window_minutes"] as? NSNumber)?.doubleValue {
            if abs(minutes - 300) < 1 { return .fiveHour }
            if abs(minutes - 10080) < 1 { return .weekly }
            if abs(minutes - 43200) < 1 || abs(minutes - 44640) < 1 { return .monthly }
        }
        let name = (quota["name"] as? String ?? "").lowercased()
        let window = (quota["window"] as? String ?? "").lowercased()
        let label = name + " " + window
        if label.contains("weekly") || label.contains("week") || label.contains("7-day") { return .weekly }
        if label.contains("5-hour") || label.contains("five hour") || label.contains("5h") { return .fiveHour }
        if window == "month" || window == "monthly" || label.contains("month") || label.contains("30-day") || label.contains("31-day") { return .monthly }
        return nil
    }

    private func addUsageSourceItems(to menu: NSMenu) {
        for source in usageSources {
            let button = MenuToggleButton(
                identifier: source.id,
                title: "Usage: \(source.name)",
                selected: selectedUsageSourceID == source.id,
                buttonType: .radio
            )
            button.target = self
            button.action = #selector(DevBoostApp.selectUsageSourceButton(_:))
            menu.addItem(menuItem(containing: button))
        }
    }

    @objc private func selectUsageSource(_ sender: NSMenuItem) {
        guard let sourceID = sender.representedObject as? String,
              usageSources.contains(where: { $0.id == sourceID }) else { return }
        selectUsageSource(id: sourceID)
    }

    @objc private func selectUsageSourceButton(_ sender: MenuToggleButton) {
        selectUsageSource(id: sender.menuIdentifier)
    }

    private func selectUsageSource(id sourceID: String) {
        guard usageSources.contains(where: { $0.id == sourceID }) else { return }
        selectedUsageSourceID = sourceID
        UserDefaults.standard.set(sourceID, forKey: DevBoostApp.selectedUsageSourceKey)
        updateUsageSourceButtonStates()
        usageMenuNeedsRebuild = usageMenuIsOpen
        refreshUsage(force: true)
    }

    private func updateUsageSourceButtonStates() {
        for item in statusMenu?.items ?? [] {
            let button = (item.view as? MenuToggleButton)
                ?? item.view?.subviews.compactMap { $0 as? MenuToggleButton }.first
            guard let button else { continue }
            button.state = button.menuIdentifier == selectedUsageSourceID ? .on : .off
        }
    }

    private func usageAccountMenuItem(id: String, title: String, selected: Bool) -> NSMenuItem {
        let button = MenuToggleButton(identifier: id, title: title, selected: selected)
        button.target = self
        button.action = #selector(DevBoostApp.toggleUsageAccountButton(_:))
        return menuItem(containing: button)
    }

    private func agyTitleGroupMenuItem(accountID: String, group: String, selected: Bool) -> NSMenuItem {
        let title = group.replacingOccurrences(of: " Models", with: "")
        let button = MenuToggleButton(identifier: accountID, title: title, selected: selected)
        button.agyGroup = group
        button.target = self
        button.action = #selector(DevBoostApp.toggleAgyTitleGroupButton(_:))
        return menuItem(containing: button)
    }

    private func menuItem(containing button: MenuToggleButton) -> NSMenuItem {
        let leftPadding: CGFloat = 12
        let container = NSView(frame: NSRect(
            x: 0,
            y: 0,
            width: button.frame.width + leftPadding,
            height: button.frame.height
        ))
        button.frame.origin.x = leftPadding
        container.addSubview(button)
        let item = NSMenuItem()
        item.view = container
        return item
    }

    private func resizeQuotaMenu(_ menu: NSMenu) {
        let font = NSFont.menuFont(ofSize: 0)
        let maxTextWidth = menu.items.compactMap { item -> CGFloat? in
            let title = item.title.isEmpty
                ? (item.view?.subviews.compactMap { ($0 as? NSButton)?.title }.first ?? "")
                : item.title
            guard !title.isEmpty else { return nil }
            return (title as NSString).size(withAttributes: [.font: font]).width
        }.max() ?? 0
        let width = max(380, ceil(maxTextWidth + 16))
        menu.minimumWidth = width
        for item in menu.items { (item.view as? UsageBarView)?.setWidth(width) }
        menu.update()
    }

    private func snapshotHasData(_ snapshot: [String: Any]?) -> Bool {
        guard let snapshot = snapshot else { return false }
        if (snapshot["credits_unlimited"] as? Bool) == true { return true }
        let quotas = snapshot["quotas"] as? [[String: Any]] ?? []
        if quotas.contains(where: { quota in
            ["used", "remaining", "limit"].contains { numberText(quota[$0]) != nil }
        }) { return true }
        let balances = snapshot["balances"] as? [[String: Any]] ?? []
        return balances.contains { numberText($0["remaining"]) != nil || numberText($0["spent"]) != nil }
    }

    private func menuBarUsageTitle(accounts: [[String: Any]], snapshots: [String: Any]) -> String {
        var summaries: [String] = []
        for account in accounts where (account["enabled"] as? Bool) ?? true {
            let aid = account["id"] as? String ?? ""
            guard selectedUsageAccountIDs.contains(aid) else { continue }
            guard let snapshot = snapshots[aid] as? [String: Any] else { continue }
            let provider = account["provider"] as? String ?? "Provider"
            let label = menuBarProviderLabel(provider)
            let rawQuotas = snapshot["quotas"] as? [[String: Any]] ?? []
            if isGroupedProvider(provider) {
                let selectedGroups = account["menubar_title_groups"] as? [String] ?? []
                let savedOrder = account["agy_group_order"] as? [String] ?? []
                let groups = savedOrder.filter { selectedGroups.contains($0) } + selectedGroups.filter { !savedOrder.contains($0) }
                for group in groups {
                    let value: String?
                    if group == "Credits" {
                        let balances = snapshot["balances"] as? [[String: Any]] ?? []
                        let credits = balances.first { ($0["currency"] as? String) == "credits" }
                        value = (credits?["remaining"] as? NSNumber).map { "\(compactNumber($0.doubleValue)) cts" }
                    } else if group == "PAYG" {
                        let balances = snapshot["balances"] as? [[String: Any]] ?? []
                        let payg = balances.first { ($0["name"] as? String) == "PAYG" }
                        value = (payg?["spent"] as? NSNumber).map { String(format: "$%.2f", $0.doubleValue) }
                    } else {
                        let groupQuotas = rawQuotas.filter {
                            ($0["name"] as? String ?? "").components(separatedBy: " · ").first == group
                        }
                        let preferred = menuBarQuotas(groupQuotas, provider: provider).first
                        value = preferred.flatMap { quota in
                            quotaRemainingPercent(quota).map { "\(String(format: "%.0f", min(100, max(0, $0))))%" }
                                ?? (quota["remaining"] as? NSNumber).map { "\(compactNumber($0.doubleValue)) left" }
                        }
                    }
                    if let value = value {
                        let title: String?
                        switch (provider.lowercased(), group) {
                        case ("grok", "Weekly"): title = label
                        case ("agy", "Gemini Models"): title = "Agy"
                        case ("agy", "Claude and GPT models"): title = "Oth"
                        case ("agy", "Credits"): title = nil
                        default: title = "\(label) \(group.replacingOccurrences(of: " Models", with: ""))"
                        }
                        summaries.append(title.map { "\($0) \(value)" } ?? value)
                    }
                }
                continue
            }
            let quotas = menuBarQuotas(rawQuotas, provider: provider)
            var value: String?
            // A failed Codex upstream query is still useful when local
            // transcript totals are available. Prefer those totals for the
            // compact status title instead of showing an old rate-limit
            // window from the same stale snapshot.
            if snapshot["stale"] as? Bool == true,
               let message = snapshot["message"] as? String,
               message.contains("Showing local usage"),
               let localUsage = snapshot["local_usage"] as? [String: Any],
               let used = (localUsage["used"] as? NSNumber)?.doubleValue {
                value = "\(compactNumber(used)) \(localUsage["unit"] as? String ?? "units") used"
            }
            for quota in quotas {
                if value != nil { break }
                if let percent = quotaRemainingPercent(quota) {
                    value = "\(String(format: "%.0f", min(100, max(0, percent))))%"
                } else if let remaining = (quota["remaining"] as? NSNumber)?.doubleValue {
                    value = "\(compactNumber(remaining)) \(quota["unit"] as? String ?? "units") left"
                } else if let used = (quota["used"] as? NSNumber)?.doubleValue {
                    value = "\(compactNumber(used)) \(quota["unit"] as? String ?? "units") used"
                }
                if value != nil { break }
            }
            if value == nil, snapshot["credits_unlimited"] as? Bool == true {
                value = "∞ credits"
            }
            if value == nil {
                let balances = snapshot["balances"] as? [[String: Any]] ?? []
                if let balance = balances.first {
                    let currency = balance["currency"] as? String ?? "USD"
                    if let remaining = (balance["remaining"] as? NSNumber)?.doubleValue {
                        let amount = String(format: "%.2f", remaining)
                        value = provider.lowercased() == "deepseek" ? amount : "\(amount) \(currency) left"
                    } else if let spent = (balance["spent"] as? NSNumber)?.doubleValue {
                        value = "\(String(format: "%.2f", spent)) \(currency) spent"
                    }
                }
            }
            if let value = value { summaries.append("\(label) \(value)") }
        }
        return summaries.isEmpty ? "DevBoost" : summaries.joined(separator: " · ")
    }

    private func menuBarQuotas(_ quotas: [[String: Any]], provider: String) -> [[String: Any]] {
        let fiveHour = quotas.filter { isFiveHourQuota($0) }
        let other = quotas.filter { !isFiveHourQuota($0) }
        return fiveHour + other
    }

    private func isFiveHourQuota(_ quota: [String: Any]) -> Bool {
        if let window = (quota["window"] as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .lowercased(),
           ["5h", "5-hour", "five_hour", "five hour"].contains(window) {
            return true
        }
        if let minutes = (quota["window_minutes"] as? NSNumber)?.intValue, minutes == 300 {
            return true
        }
        let name = (quota["name"] as? String ?? "").lowercased()
        return name.contains("5h") || name.contains("5-hour") || name.contains("five hour")
    }

    /// Providers whose quotas are split into independently toggled groups
    /// (per-group dropdown visibility, menubar-title selection, and order).
    private func isGroupedProvider(_ provider: String) -> Bool {
        ["agy", "grok"].contains(provider.lowercased())
    }

    private func grokPaygMenuText(_ balance: [String: Any]) -> String {
        let mode = (balance["mode"] as? String ?? "").trimmingCharacters(in: .whitespaces)
        let label = mode.isEmpty ? "Pay as you go" : mode.prefix(1).uppercased() + mode.dropFirst()
        guard let spent = (balance["spent"] as? NSNumber)?.doubleValue else { return label }
        if let limit = (balance["limit"] as? NSNumber)?.doubleValue {
            return "\(label) · \(String(format: "$%.2f", spent)) of \(String(format: "$%.2f", limit)) spent"
        }
        return "\(label) · \(String(format: "$%.2f", spent)) spent"
    }

    private func menuBarProviderLabel(_ provider: String) -> String {
        switch provider.lowercased() {
        case "codex": return "Cdx"
        case "agy": return "Agy"
        case "claude": return "Cl"
        case "grok": return "Grk"
        case "mistral": return "Mst"
        case "deepseek": return "Ds"
        case "opencode": return "OC"
        default: return provider.prefix(1).uppercased() + provider.dropFirst().prefix(2)
        }
    }

    private func numberText(_ value: Any?) -> String? {
        guard let number = value as? NSNumber else { return nil }
        let raw = number.doubleValue
        if raw.rounded() == raw {
            return String(Int(raw))
        }
        return String(format: "%.2f", raw)
    }

    private func moneyText(_ value: Any?) -> String? {
        guard let number = value as? NSNumber else { return nil }
        return String(format: "%.2f", number.doubleValue)
    }

    private func quotaMenuDetail(_ quota: [String: Any], reset: String? = nil, provider: String? = nil) -> String {
        var name = quota["name"] as? String ?? "Usage limit"
        if provider?.lowercased() == "agy" {
            name = name.replacingOccurrences(of: "Weekly Limit Remaining", with: "Weekly")
        }
        return name + (reset.map { " · \($0)" } ?? "")
    }

    private func quotaMenuValue(_ quota: [String: Any]) -> String? {
        let unit = quota["unit"] as? String ?? "units"
        let remaining = (quota["remaining"] as? NSNumber)?.doubleValue
        let used = (quota["used"] as? NSNumber)?.doubleValue
        let limit = (quota["limit"] as? NSNumber)?.doubleValue
        let percent = quotaRemainingPercent(quota)
        if let percent = percent {
            let clamped = min(100, max(0, percent))
            return "\(String(format: "%.0f", clamped))% left"
        }
        if let remaining = remaining {
            return "\(compactNumber(remaining)) \(unit) left"
        }
        if let used = used, let limit = limit {
            return "\(compactNumber(max(0, limit - used))) \(unit) left"
        }
        if let used = used {
            return "\(compactNumber(used)) \(unit)"
        }
        return nil
    }

    private func quotaRemainingPercent(_ quota: [String: Any]) -> Double? {
        let unit = quota["unit"] as? String ?? "units"
        let remaining = (quota["remaining"] as? NSNumber)?.doubleValue
        let used = (quota["used"] as? NSNumber)?.doubleValue
        let limit = (quota["limit"] as? NSNumber)?.doubleValue
        if unit == "%", let remaining = remaining {
            return remaining
        }
        if let limit = limit, limit > 0, let remaining = remaining {
            return remaining / limit * 100
        }
        if let limit = limit, limit > 0, let used = used {
            return (limit - used) / limit * 100
        }
        return nil
    }

    private func compactNumber(_ value: Double) -> String {
        let magnitude = abs(value)
        let scale: (Double, String) = magnitude >= 1_000_000_000 ? (1_000_000_000, "B")
            : magnitude >= 1_000_000 ? (1_000_000, "M")
            : magnitude >= 1_000 ? (1_000, "K") : (1, "")
        let scaled = value / scale.0
        let precision = scale.0 == 1 || abs(scaled) >= 100 ? 0 : 1
        let text = String(format: "%.*f", precision, scaled)
        return text.hasSuffix(".0") ? String(text.dropLast(2)) + scale.1 : text + scale.1
    }

    private func deepSeekBalanceNumber(_ value: Double) -> String {
        abs(value) < 100 ? String(format: "%.2f", value) : compactNumber(value)
    }

    private func quotaResetDate(_ value: Any?) -> Date? {
        if let number = value as? NSNumber {
            let seconds = number.doubleValue
            return Date(timeIntervalSince1970: seconds < 1_000_000_000_000 ? seconds : seconds / 1000)
        } else if let string = value as? String {
            let parser = ISO8601DateFormatter()
            if let parsed = parser.date(from: string) {
                return parsed
            } else {
                parser.formatOptions.insert(.withFractionalSeconds)
                return parser.date(from: string)
            }
        }
        return nil
    }

    private func formatResetTime(_ value: Any?) -> String? {
        let date = quotaResetDate(value)
        guard let date = date else { return nil }
        let minutes = Int(ceil(date.timeIntervalSinceNow / 60))
        guard minutes > 0 else { return "Resets now" }
        if minutes < 60 { return "Resets in \(minutes)m" }
        let hours = minutes / 60
        let remainingMinutes = minutes % 60
        if hours < 24 {
            return "Resets in \(hours)h\(remainingMinutes > 0 ? "\(remainingMinutes)m" : "")"
        }
        let days = hours / 24
        let remainingHours = hours % 24
        if days < 7 {
            return "Resets in \(days)d\(remainingHours > 0 ? "\(remainingHours)h" : "")"
        }
        let weeks = days / 7
        let remainingDays = days % 7
        return "Resets in \(weeks)w\(remainingDays > 0 ? "\(remainingDays)d" : "")"
    }

    @objc private func openDashboard() {
        let port = dashboardPort()
        NSWorkspace.shared.open(URL(string: "http://127.0.0.1:\(port)")!)
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }

    private func dashboardPort() -> String {
        let args = Array(CommandLine.arguments.dropFirst())
        for (index, arg) in args.enumerated() where (arg == "--port" || arg == "-p") && index + 1 < args.count {
            return args[index + 1]
        }
        return ProcessInfo.processInfo.environment["DEVBOOST_DASHBOARD_PORT"] ?? "3080"
    }

    private func runCommand(pythonArguments: [String]) {
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        task.arguments = ["-u", backendScript()] + pythonArguments
        var environment = runtimeEnvironment()
        environment["DEVBOOST_SESSION_TOKEN"] = dashboardSessionToken
        task.environment = environment
        task.standardOutput = FileHandle.standardOutput
        task.standardError = FileHandle.standardError
        task.terminationHandler = { child in
            nativeDiagnostic("backend_exited", ["child_pid": child.processIdentifier,
                                               "status": child.terminationStatus])
            if pythonArguments.first == "serve" {
                DispatchQueue.main.async { NSApp.terminate(nil) }
            }
        }
        backend = task
        do {
            try task.run()
            nativeDiagnostic("backend_started", ["child_pid": task.processIdentifier])
        } catch {
            nativeDiagnostic("backend_start_failed")
            fputs("DevBoost could not start its backend: \(error)\n", stderr)
            NSApp.terminate(nil)
        }
    }

}

private func backendScript() -> String {
    guard let script = Bundle.main.path(forResource: "devboost", ofType: "py") else {
        fatalError("DevBoost backend is missing from the app bundle")
    }
    return script
}

private func runtimeEnvironment() -> [String: String] {
    var environment = ProcessInfo.processInfo.environment
    environment["DEVBOOST_APP_DIR"] = appState
    environment["DEVBOOST_LOG_DIR"] = logState
    return environment
}

private func runWorker(executable: String, arguments: [String]) -> Int32 {
    let task = Process()
    task.executableURL = URL(fileURLWithPath: executable)
    task.arguments = arguments
    task.environment = runtimeEnvironment()
    task.standardOutput = FileHandle.standardOutput
    task.standardError = FileHandle.standardError
    do {
        try task.run()
        nativeDiagnostic("worker_started", ["child_pid": task.processIdentifier,
                                             "executable": executable])
        task.waitUntilExit()
        nativeDiagnostic("worker_exited", ["child_pid": task.processIdentifier,
                                            "status": task.terminationStatus])
        return task.terminationStatus
    } catch {
        nativeDiagnostic("worker_start_failed", ["executable": executable])
        fputs("DevBoost worker could not start: \(error)\n", stderr)
        return 1
    }
}

private final class UsageBarView: NSView {
    enum Kind { case fiveHour, weekly, monthly }
    private let remainingPercent: Double
    private let kind: Kind
    private let resetDate: Date?
    private let windowMinutes: Double?
    private var barWidth: CGFloat = 380

    private var defaultWindowMinutes: Double {
        switch kind {
        case .fiveHour: return 300
        case .weekly: return 10080
        case .monthly: return 30 * 24 * 60
        }
    }

    init(remainingPercent: Double, kind: Kind, resetDate: Date?, windowMinutes: Double?) {
        self.remainingPercent = min(100, max(0, remainingPercent))
        self.kind = kind
        self.resetDate = resetDate
        self.windowMinutes = windowMinutes
        super.init(frame: NSRect(x: 0, y: 0, width: 380, height: 26))
        setAccessibilityRole(.progressIndicator)
        setAccessibilityLabel(kind == .weekly ? "Weekly limit" : (kind == .monthly ? "Monthly limit" : "Five hour limit"))
        setAccessibilityValue("\(Int(self.remainingPercent.rounded())) percent left")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override var intrinsicContentSize: NSSize { NSSize(width: barWidth, height: 26) }

    func setWidth(_ width: CGFloat) {
        barWidth = width
        frame.size.width = width
        invalidateIntrinsicContentSize()
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        super.draw(dirtyRect)
        let icon = NSImage(systemSymbolName: kind == .fiveHour ? "clock" : "calendar", accessibilityDescription: nil)
        icon?.draw(in: NSRect(x: 24, y: 7, width: 13, height: 13))
        let label = kind == .weekly ? "Week" : (kind == .monthly ? "Month" : "5h")
        (label as NSString).draw(at: NSPoint(x: 44, y: 6), withAttributes: [
            .font: NSFont.systemFont(ofSize: 12), .foregroundColor: NSColor.secondaryLabelColor
        ])
        let barX: CGFloat = 92
        let barRight = bounds.width - 108
        let barWidth = max(20, barRight - barX)
        let count = kind == .weekly ? 7 : 1
        let gap: CGFloat = count == 7 ? 3 : 0
        let segmentWidth = (barWidth - CGFloat(count - 1) * gap) / CGFloat(count)
        let fraction = remainingPercent / 100
        let tint: NSColor = fraction < 0.2 ? .systemRed : (fraction < 0.5 ? .systemYellow : .systemGreen)
        for index in 0..<count {
            let rect = NSRect(x: barX + CGFloat(index) * (segmentWidth + gap), y: 10, width: segmentWidth, height: 6)
            let path = NSBezierPath(roundedRect: rect, xRadius: 3, yRadius: 3)
            NSColor.labelColor.withAlphaComponent(0.13).setFill()
            path.fill()
            let fill = min(1, max(0, (fraction - Double(index) / Double(count)) * Double(count)))
            if fill > 0 {
                NSGraphicsContext.saveGraphicsState()
                path.addClip()
                tint.setFill()
                NSRect(x: rect.minX, y: rect.minY, width: segmentWidth * CGFloat(fill), height: rect.height).fill()
                NSGraphicsContext.restoreGraphicsState()
            }
        }
        if let resetDate = resetDate {
            let duration = max(1, (windowMinutes ?? defaultWindowMinutes) * 60)
            let left = min(1, max(0, resetDate.timeIntervalSinceNow / duration))
            let markerX = barX + barWidth * CGFloat(left)
            NSColor.black.withAlphaComponent(0.45).setFill()
            NSRect(x: markerX - 1.5, y: 6, width: 3, height: 14).fill()
            NSColor.white.setFill()
            NSRect(x: markerX - 0.75, y: 6, width: 1.5, height: 14).fill()
        }
        let percentText = "\(Int(remainingPercent.rounded()))%" as NSString
        percentText.draw(in: NSRect(x: bounds.width - 102, y: 5, width: 42, height: 18), withAttributes: [
            .font: NSFont.monospacedDigitSystemFont(ofSize: 12, weight: .semibold),
            .foregroundColor: NSColor.labelColor
        ])
        if let resetDate = resetDate {
            let seconds = max(0, resetDate.timeIntervalSinceNow)
            let days = Int(seconds) / 86400
            let hours = (Int(seconds) % 86400) / 3600
            let minutes = (Int(seconds) % 3600) / 60
            let time = days > 0 ? "\(days)d\(hours)h" : "\(hours)h\(String(format: "%02d", minutes))m"
            (time as NSString).draw(in: NSRect(x: bounds.width - 58, y: 5, width: 56, height: 18), withAttributes: [
                .font: NSFont.monospacedDigitSystemFont(ofSize: 11, weight: .medium),
                .foregroundColor: NSColor.secondaryLabelColor
            ])
        }
    }
}
