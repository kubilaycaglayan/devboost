import os
import unittest


class TestMenuBarUsage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "macos", "DevBoost.swift"))
        with open(path, encoding="utf-8") as source:
            cls.swift = source.read()

    def test_usage_is_flattened_into_root_menu(self):
        self.assertIn("private var statusMenu: NSMenu?", self.swift)
        self.assertIn("acquireSingleInstanceLock()", self.swift)
        self.assertIn("flock(descriptor, LOCK_EX | LOCK_NB)", self.swift)
        self.assertNotIn('NSMenuItem(title: "AI Usage"', self.swift)
        self.assertNotIn("usageItem.submenu", self.swift)
        self.assertIn('menu.addItem(withTitle: "Open Dashboard"', self.swift)
        self.assertIn('menu.addItem(withTitle: "Quit DevBoost"', self.swift)

    def test_root_menu_contains_quota_and_reset_details_without_balance_banner(self):
        self.assertNotIn("Balance:", self.swift)
        for text in ("Resets in ", "\\(resetCount) \\(noun) available"):
            self.assertIn(text, self.swift)
        self.assertIn('resetCount = max(0, (snapshot?["available_resets"] as? NSNumber)?.intValue ?? 0)', self.swift)
        self.assertNotIn('resetCount += 1', self.swift)
        self.assertIn('if provider.lowercased() == "codex", resetCount > 0', self.swift)
        self.assertIn("addIndentedItem", self.swift)
        self.assertIn('return "\\(String(format: "%.0f", clamped))% left"', self.swift)
        self.assertIn('return name + (reset.map { " · \\($0)" } ?? "")', self.swift)
        self.assertIn('indentationLevel: 2', self.swift)
        self.assertIn("compactNumber(max(0, limit - used))", self.swift)
        self.assertIn("item.isEnabled = true", self.swift)

    def test_menu_bar_follows_quota_order_and_omits_empty_accounts(self):
        self.assertIn("let orderedAccounts = accounts.filter", self.swift)
        self.assertIn("self.snapshotHasData", self.swift)
        self.assertIn("No usage data available", self.swift)
        self.assertIn('let quotas = snapshot["quotas"] as? [[String: Any]] ?? []', self.swift)
        self.assertIn('account["show_in_menubar_dropdown"] as? Bool != false', self.swift)
        self.assertIn('["__dropdown__", account["show_in_menubar_dropdown"] as? Bool == false ? "hidden" : "shown"]', self.swift)

    def test_opening_menu_forces_a_quota_refresh(self):
        self.assertIn("NSMenuDelegate", self.swift)
        self.assertIn("func menuWillOpen(_ menu: NSMenu)", self.swift)
        self.assertIn("refreshUsage(force: true)", self.swift)
        self.assertIn("withTimeInterval: 5, repeats: true", self.swift)
        self.assertIn('if force { queryItems.append(URLQueryItem(name: "refresh", value: "1")) }', self.swift)
        self.assertIn("func menuDidClose(_ menu: NSMenu)", self.swift)
        self.assertIn("usageMenuIsOpen", self.swift)
        self.assertIn("Syncing usage…", self.swift)
        self.assertIn("usageSyncStatus()", self.swift)
        self.assertIn("private var usageIsLoading = false", self.swift)
        self.assertIn('setUsageMenuStatus("Loading" + String(repeating: ".", count: phase))', self.swift)
        self.assertIn("RunLoop.main.add(statusTimer, forMode: .common)", self.swift)
        self.assertIn('return "Synced \\(elapsed / 60)m ago"', self.swift)

    def test_menubar_usage_targets_the_configured_remote_server(self):
        self.assertIn('URL(string: "\\(baseURL)/api/servers/active")!', self.swift)
        self.assertIn('let webActiveID = root?["active_server_id"] as? String', self.swift)
        self.assertIn('URLQueryItem(name: "server", value: sourceID)', self.swift)
        self.assertIn('private func requestUsage(url: URL, cachedOnly: Bool = false)', self.swift)

    def test_usage_request_authenticates_with_backend_session(self):
        self.assertIn("private let dashboardSessionToken = UUID().uuidString", self.swift)
        self.assertIn('request.setValue("devboost_session=\\(dashboardSessionToken)"', self.swift)
        self.assertIn('environment["DEVBOOST_SESSION_TOKEN"] = dashboardSessionToken', self.swift)

    def test_status_item_shows_compact_usage_title(self):
        self.assertIn("private func menuBarUsageTitle", self.swift)
        self.assertIn('case "codex": return "Cdx"', self.swift)
        self.assertIn('case "agy": return "Agy"', self.swift)
        self.assertIn('value = "\\(String(format: "%.0f", min(100, max(0, percent))))%"', self.swift)
        self.assertIn('summaries.append("\\(label) \\(value)")', self.swift)
        self.assertIn('summaries.joined(separator: " · ")', self.swift)
        self.assertIn('min(100, max(0, percent))', self.swift)
        self.assertIn("setStatusItemTitle(self.menuBarUsageTitle", self.swift)
        self.assertNotIn("StatusTitleField", self.swift)
        self.assertIn('button.title = title', self.swift)
        self.assertIn("statusItem?.isVisible = menubarEnabled", self.swift)
        self.assertIn("button.alphaValue = 1", self.swift)
        self.assertIn("button.appearsDisabled = false", self.swift)
        self.assertIn("statusItem?.length = NSStatusItem.variableLength", self.swift)

    def test_status_item_supports_non_percentage_providers(self):
        self.assertIn('case "claude": return "Cl"', self.swift)
        self.assertIn('case "deepseek": return "Ds"', self.swift)
        self.assertIn('case "opencode": return "OC"', self.swift)
        self.assertIn('value = "\\(compactNumber(remaining)) \\(quota["unit"] as? String ?? "units") left"', self.swift)
        self.assertIn('value = "\\(compactNumber(used)) \\(quota["unit"] as? String ?? "units") used"', self.swift)
        self.assertIn('let amount = String(format: "%.2f", remaining)', self.swift)
        self.assertIn('value = provider.lowercased() == "deepseek" ? amount : "\\(amount) \\(currency) left"', self.swift)
        self.assertIn('value = "\\(String(format: "%.2f", spent)) \\(currency) spent"', self.swift)
        self.assertIn('value = "∞ credits"', self.swift)
        self.assertNotIn('value = "L:', self.swift)
        self.assertNotIn('value = "U:', self.swift)
        self.assertNotIn('value = "B:', self.swift)

    def test_deepseek_balance_is_rendered_in_dropdown_without_balance_label(self):
        self.assertIn('if provider.lowercased() == "deepseek" {', self.swift)
        self.assertIn('let balances = snapshot?["balances"] as? [[String: Any]] ?? []', self.swift)
        self.assertIn('self.addIndentedItem(to: menu, title: "\\(self.deepSeekBalanceNumber(remaining)) \\(currency) left")', self.swift)
        self.assertIn('self.addIndentedItem(to: menu, title: "\\(self.deepSeekBalanceNumber(spent)) \\(currency) spent")', self.swift)
        self.assertIn('abs(value) < 100 ? String(format: "%.2f", value) : compactNumber(value)', self.swift)
        self.assertNotIn('title: "Topped up"', self.swift)

    def test_percentage_quota_rows_use_segmented_bars_and_pace_markers(self):
        self.assertIn("private final class UsageBarView: NSView", self.swift)
        self.assertIn("item.view = UsageBarView(", self.swift)
        self.assertIn("private func resizeQuotaMenu(_ menu: NSMenu)", self.swift)
        self.assertIn("let width = max(380, ceil(maxTextWidth + 16))", self.swift)
        self.assertIn("menu.update()", self.swift)
        self.assertIn("func setWidth(_ width: CGFloat)", self.swift)
        self.assertIn("let count = kind == .weekly ? 7 : 1", self.swift)
        self.assertIn("if let resetDate = resetDate", self.swift)
        self.assertIn("windowMinutes ?? defaultWindowMinutes", self.swift)
        self.assertIn("case .fiveHour: return 300", self.swift)
        self.assertIn("case .weekly: return 10080", self.swift)
        self.assertNotIn("NSNull()", self.swift)
        self.assertIn('name = name.replacingOccurrences(of: "Weekly Limit Remaining", with: "Weekly")', self.swift)

    def test_menubar_can_select_this_mac_or_active_remote_sources(self):
        self.assertIn('private static let selectedUsageSourceKey', self.swift)
        self.assertIn('UsageSource(id: "local", name: "This Mac")', self.swift)
        self.assertIn('URL(string: "\\(baseURL)/api/servers/active")!', self.swift)
        self.assertIn('private func addUsageSourceItems(to menu: NSMenu)', self.swift)
        self.assertIn('@objc private func selectUsageSource(_ sender: NSMenuItem)', self.swift)
        self.assertIn('URLQueryItem(name: "server", value: sourceID)', self.swift)

    def test_new_installation_selects_enabled_accounts_for_compact_title(self):
        self.assertIn("private var hasSavedUsageSelection", self.swift)
        self.assertIn("if !self.hasSavedUsageSelection", self.swift)
        self.assertIn("initialSelection = Set(accounts.compactMap", self.swift)
        self.assertIn("UserDefaults.standard.set(Array(initialSelection).sorted()", self.swift)

    def test_status_item_prefers_local_usage_for_stale_codex_fallback(self):
        self.assertIn('message.contains("Showing local usage")', self.swift)
        self.assertIn('snapshot["local_usage"] as? [String: Any]', self.swift)
        self.assertIn('value = "\\(compactNumber(used)) \\(localUsage["unit"] as? String ?? "units") used"', self.swift)

    def test_usage_accounts_are_checkable_and_persisted(self):
        self.assertIn("menu.autoenablesItems = false", self.swift)
        self.assertIn("selectedUsageAccountIDs", self.swift)
        self.assertIn("toggleUsageAccount", self.swift)
        self.assertIn("private final class MenuToggleButton: NSButton", self.swift)
        self.assertIn("private func menuItem(containing button: MenuToggleButton)", self.swift)
        self.assertIn("let leftPadding: CGFloat = 12", self.swift)
        self.assertIn("button.frame.origin.x = leftPadding", self.swift)
        self.assertIn("private func usageAccountMenuItem(id: String, title: String, selected: Bool)", self.swift)
        self.assertIn("toggleUsageAccountButton", self.swift)
        self.assertIn("UserDefaults.standard.set(Array(selectedUsageAccountIDs).sorted()", self.swift)

    def test_interactive_menu_rows_use_embedded_controls_to_stay_open(self):
        self.assertIn("item.view = container", self.swift)
        self.assertIn("selectUsageSourceButton", self.swift)
        self.assertIn("toggleUsageAccountButton", self.swift)

    def test_agy_menubar_title_uses_selected_groups_and_prefers_5h(self):
        self.assertIn("private func menuBarQuotas(_ quotas: [[String: Any]], provider: String)", self.swift)
        self.assertIn("private func isFiveHourQuota(_ quota: [String: Any]) -> Bool", self.swift)
        self.assertIn('let selectedGroups = account["menubar_title_groups"] as? [String] ?? []', self.swift)
        self.assertIn('let groups = savedOrder.filter { selectedGroups.contains($0) }', self.swift)
        self.assertIn('case ("agy", "Gemini Models"): title = "Agy"', self.swift)
        self.assertIn('case ("agy", "Claude and GPT models"): title = "Oth"', self.swift)
        self.assertIn('case ("agy", "Credits"): title = nil', self.swift)
        self.assertIn('"\\(compactNumber($0.doubleValue)) cts"', self.swift)
        self.assertIn('summaries.append(title.map { "\\($0) \\(value)" } ?? value)', self.swift)
        self.assertIn('["5h", "5-hour", "five_hour", "five hour"].contains(window)', self.swift)
        self.assertIn('let quotas = snapshot?["quotas"] as? [[String: Any]] ?? []', self.swift)
        self.assertIn('let hiddenGroups = Set(account["hidden_menubar_groups"] as? [String] ?? [])', self.swift)
        self.assertIn('for group in orderedGroups where !hiddenGroups.contains(group)', self.swift)
        self.assertIn('agyTitleGroupMenuItem(accountID: aid, group: group,', self.swift)
        self.assertNotIn('title: "Show in menu bar item"', self.swift)
        self.assertNotIn('self.addIndentedItem(to: menu, title: group.replacingOccurrences', self.swift)
        self.assertIn('toggleAgyTitleGroupButton', self.swift)
        self.assertIn('withTimeInterval: 1, repeats: true', self.swift)
        self.assertIn('URLQueryItem(name: "cached_only", value: "1")', self.swift)
        self.assertIn('if cachedOnly && visibility == self.lastUsageGroupVisibility && !self.usageMenuNeedsRebuild { return }', self.swift)
        self.assertIn('requestUsage(sourceID: selectedUsageSourceID ?? "local", force: false, cachedOnly: true)', self.swift)

    def test_grok_uses_independent_weekly_and_payg_groups(self):
        self.assertIn('case "grok": return "Grk"', self.swift)
        self.assertIn('["agy", "grok"].contains(provider.lowercased())', self.swift)
        self.assertIn('if self.isGroupedProvider(provider) {', self.swift)
        self.assertIn('if isGroupedProvider(provider) {', self.swift)
        self.assertIn('if payg != nil { liveGroups.append("PAYG") }', self.swift)
        self.assertIn('self.addIndentedItem(to: menu, title: self.grokPaygMenuText(payg))', self.swift)
        self.assertIn('case ("grok", "Weekly"): title = label', self.swift)
        self.assertIn('value = (payg?["spent"] as? NSNumber).map { String(format: "$%.2f", $0.doubleValue) }', self.swift)

    def test_monthly_mistral_quota_uses_native_month_bar(self):
        self.assertIn("enum Kind { case fiveHour, weekly, monthly }", self.swift)
        self.assertIn('if abs(minutes - 43200) < 1 || abs(minutes - 44640) < 1 { return .monthly }', self.swift)
        self.assertIn('if window == "month" || window == "monthly"', self.swift)
        self.assertIn('kind == .monthly ? "Monthly limit" : "Five hour limit"', self.swift)
        self.assertIn('kind == .monthly ? "Month" : "5h"', self.swift)
        self.assertIn("case .monthly: return 30 * 24 * 60", self.swift)
        self.assertIn("windowMinutes ?? defaultWindowMinutes", self.swift)


if __name__ == "__main__":
    unittest.main()
