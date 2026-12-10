import { Suspense, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import OutlookGate from "../components/OutlookGate";
import {
  BadgeDollarSign,
  Briefcase,
  BarChart3,
  ChevronDown,
  LayoutDashboard,
  Menu,
  PanelLeftClose,
  PanelLeftOpen,
  X,
  Shield,
  UserCheck,
  Users,
  FileTextIcon,
  Users2,
  ShieldAlert,
  CalendarCheck2,
  UserPlus,
  Send,
  Clock,
  TrendingUp,
  LineChart,
  Globe2,
  Bot,
  FolderKanban,
  AlertOctagon,
  MessageSquareText,
  Receipt,
  Settings,
  Building2,
  MapPin,
  Network,
  Award,
  Target,
  KeyRound,
  Linkedin,
} from "lucide-react";
import cx from "../utils/cx";
import ScreenErrorBoundary from "../components/ScreenErrorBoundary";
import TopBar from "./TopBar";
import FlashWidget from "../components/FlashWidget";
import { useLocation, useNavigate } from "react-router-dom";
import { Outlet } from "react-router-dom";
import InterviewAlerts from "../components/InterviewAlerts";
import PageRequestErrors from "../components/PageRequestErrors";
import { installClickRefresh } from "../utils/softRefresh";

// Constants

// MODULE_CONFIG removed: backend permission system filters navigation items

// Dynamic navigation driven by role template permissions from backend
// Navigation structure is fetched from /hr/me/navigation endpoint
// which returns groups and items filtered by user's actual permissions (175 resources)

// Icon mapping for resource names AND module/group icons (by name string)
const ICON_MAP_BY_RESOURCE = {
  "candidates": Users,
  "jobs": Briefcase,
  "interviews": Users,
  "offers": FileTextIcon,
  "employees": Users2,
  "timesheets": Clock,
  "invoices": Receipt,
  "reports": BarChart3,
  "users": Shield,
  "roles": Shield,
  "role_templates": Settings,
  "dashboard": LayoutDashboard,
  "my_tasks": UserCheck,
  "my_timesheet": Clock,
  "my_expenses": BadgeDollarSign,
  "my_performance": Target,
  "profile": UserPlus,
  "users_access_control": Shield,
  "certifications": Award,
  "business_units": Building2,
  "delivery_centers": MapPin,
  "organizational_hierarchy": Network,
  "goals": Target,
  "api_keys": KeyRound,
  "executive_revenue_dashboard": LineChart,
  "revenue": TrendingUp,
  "agents": Bot,
  "projects": FolderKanban,
  "clients": Globe2,
  "opportunities": TrendingUp,
  "offer_letters": FileTextIcon,
  "submissions": Send,
  "allocations": CalendarCheck2,
  "expenses": BadgeDollarSign,
  "notifications": MessageSquareText,
  "error_logs": AlertOctagon,
  "audit_logs": ShieldAlert,
  "configuration": Settings,
};

// Nav item keys arrive as resource names ("role-templates"); the map uses underscores.
const iconForResource = (key) => ICON_MAP_BY_RESOURCE[String(key || "").replace(/-/g, "_")] || Briefcase;

// Map icon names (strings from backend) to icon components
const ICON_COMPONENTS_BY_NAME = {
  "Linkedin": Linkedin,
  "LayoutDashboard": LayoutDashboard,
  "Bot": Bot,
  "Users": Users,
  "Users2": Users2,
  "Briefcase": Briefcase,
  "Video": Users,
  "FileText": FileTextIcon,
  "Clock": Clock,
  "Receipt": Receipt,
  "BarChart3": BarChart3,
  "BarChart2": BarChart3,
  "BadgeDollarSign": BadgeDollarSign,
  "Shield": Shield,
  "Lock": Shield,
  "Settings": Settings,
  "Home": LayoutDashboard,
  "TrendingUp": TrendingUp,
  "MessageCircle": MessageSquareText,
  "Bell": AlertOctagon,
  "CheckSquare": UserCheck,
  "DollarSign": BadgeDollarSign,
  "Eye": UserCheck,
  "Calendar": CalendarCheck2,
  "MessageSquare": MessageSquareText,
  "CheckCircle": UserCheck,
  "Building": LayoutDashboard,
  "AlertCircle": AlertOctagon,
  "File": FileTextIcon,
  "Award": UserPlus,
};

// Menu from the backend (already filtered by the role template's permissions); each item
// carries its route, so the client keeps no path table of its own.
async function fetchNavigationFromBackend() {
  const { getNavigationGroups } = await import("../services/api/navigation");
  const groups = await getNavigationGroups();
  return groups.map((group) => ({
    ...group,
    items: group.items.map((item) => ({
      key: item.key,
      label: item.label,
      icon: iconForResource(item.key),
      path: item.route,
    })),
  }));
}

// The sidebar's collapsed state survives reloads. Storage can be unavailable (private mode, blocked cookies);
// then the sidebar simply starts expanded, which is the intentional fallback.
const SIDEBAR_STORAGE_KEY = "wros.sidebar.collapsed";
// Only a choice the user made is stored. null means "no choice yet": the sidebar follows the viewport.
const readManualPreference = () => {
  try {
    const value = window.localStorage.getItem(SIDEBAR_STORAGE_KEY);
    if (value === "1") return true;
    if (value === "0") return false;
    return null;
  } catch {
    return null;
  }
};
const writeManualPreference = (collapsed) => {
  try {
    window.localStorage.setItem(SIDEBAR_STORAGE_KEY, collapsed ? "1" : "0");
  } catch {
    // Storage unavailable: the choice lasts for this page view only.
  }
};
// Approved (#606): the full sidebar at 1280px and wider; the icon rail below it.
const AUTO_COLLAPSE_QUERY = "(min-width: 1280px)";
const DESKTOP_QUERY = "(min-width: 768px)";
const isDesktop = () => window.matchMedia(DESKTOP_QUERY).matches;

const isEditableTarget = (target) =>
  target instanceof HTMLElement &&
  (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));


export default function Shell({
  role,
  screen,
  setScreen,
  onLogout,
  onSearchFocus,
  setSelectedCandidateData,
  setSelectedJobId,
}) {
  const navigate = useNavigate();
  const location = useLocation();


  // Fetch navigation structure from backend based on role template permissions (all 175 resources)
  const [nav, setNav] = useState({
    standalone: [],
    groups: []
  });

  // Every click (and every saved change) refreshes the open screen's data in the background
  useEffect(() => installClickRefresh(), []);

  useEffect(() => {
    const loadNavigation = async () => {
      try {
        // Fetch pre-built navigation from backend (already filtered by user permissions)
        // Backend returns only items the user has permission to see - no frontend filtering needed
        const navGroups = await fetchNavigationFromBackend();

        setNav({ standalone: [], groups: navGroups });} catch (error) {
        console.error("Failed to load navigation:", error);
        // Fallback: try loading again with no special handling
        try {
          const navGroups = await fetchNavigationFromBackend();
          setNav({ standalone: [], groups: navGroups });
        } catch (retryError) {
          console.error("Navigation reload failed:", retryError);
          // CRITICAL FIX: Show error banner instead of empty navigation
          setNav({
            standalone: [],
            groups: [{
              label: "Error",
              icon: "AlertCircle",
              items: [{
                key: "nav-error",
                label: `Navigation failed to load: ${retryError.message}. Please refresh the page.`,
                icon: "AlertOctagon",
                path: "#"
              }]
            }]
          });
        }
      }
    };

    loadNavigation();
  }, []); // Load once on component mount - backend already filters permissions

  const [openGroups, setOpenGroups] = useState(() => new Set());

  // Desktop: icon rail (collapsed) or full sidebar. Mobile: off-canvas drawer opened from the top bar.
  const [collapsed, setCollapsed] = useState(() => {
    const manual = readManualPreference();
    return manual !== null ? manual : !window.matchMedia(AUTO_COLLAPSE_QUERY).matches;
  });
  const collapsedRef = useRef(collapsed);
  collapsedRef.current = collapsed;
  // Every user toggle (button or Ctrl/Cmd+B) makes a manual choice that overrides the viewport.
  const toggleCollapsed = () => {
    const next = !collapsedRef.current;
    writeManualPreference(next);
    setCollapsed(next);
  };
  const [mobileOpen, setMobileOpen] = useState(false);
  // Collapsed rail: the group whose items float out beside its icon. Rendered in a portal, because the
  // sidebar scrolls and an absolutely positioned panel inside it would be clipped.
  const [flyout, setFlyout] = useState(null); // { label, top, left } | null
  const flyoutRef = useRef(null);

  // Labels show unless the desktop rail is collapsed. The drawer on mobile always shows labels.
  const iconOnly = collapsed && !mobileOpen;

  // Automatic state: follow the viewport across the breakpoint, unless the user has made a choice.
  useEffect(() => {
    const media = window.matchMedia(AUTO_COLLAPSE_QUERY);
    const onChange = (event) => {
      if (readManualPreference() === null) setCollapsed(!event.matches);
    };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  // Route change (any navigation) closes the drawer and any flyout.
  useEffect(() => {
    setMobileOpen(false);
    setFlyout(null);
  }, [location.pathname]);

  // Keyboard: Ctrl/Cmd+B toggles the sidebar (the drawer on mobile); Escape closes the drawer or a flyout.
  useEffect(() => {
    const onKey = (event) => {
      if (event.key === "Escape") {
        setFlyout(null);
        setMobileOpen(false);
        return;
      }
      const isToggle = (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey
        && event.key.toLowerCase() === "b";
      if (!isToggle || isEditableTarget(event.target)) return;
      event.preventDefault();
      if (isDesktop()) toggleCollapsed();
      else setMobileOpen((value) => !value);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // A drawer left open while the window grows to desktop width would show labels in a collapsed rail: close it.
  useEffect(() => {
    const media = window.matchMedia(DESKTOP_QUERY);
    const onChange = (event) => { if (event.matches) setMobileOpen(false); };
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);

  // Flyout: close on an outside click, on scroll or resize (its position would be stale), and on Escape.
  useEffect(() => {
    if (!flyout) return undefined;
    const onMouseDown = (event) => {
      if (flyoutRef.current?.contains(event.target)) return;
      if (event.target.closest?.("[data-flyout-trigger]")) return; // the trigger toggles it itself
      setFlyout(null);
    };
    const close = () => setFlyout(null);
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [flyout]);

  // Auto-expand whichever group contains the current route -- so
  // navigating in (e.g. a deep link, or a redirect after an action)
  // never leaves you looking at a collapsed group with no indication
  // of where you are.
  useEffect(() => {
    const activeGroup = nav.groups.find((g) =>
      g.landing === location.pathname || g.items.some((item) => item.path === location.pathname),
    );
    if (activeGroup) {
      setOpenGroups((prev) => new Set(prev).add(activeGroup.label));
    }
  }, [location.pathname, nav.groups]);

  const toggleGroup = (label) => {
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(label)) next.delete(label);
      else next.add(label);
      return next;
    });
  };

  // Every navigation from the sidebar goes through here, so the drawer and flyout close even when the
  // user picks the page they are already on (no pathname change, so the effect above would not fire).
  const go = (path) => {
    setMobileOpen(false);
    setFlyout(null);
    navigate(path);
  };

  // Clicking a menu group opens its own dashboard when it has one (CEO 2026-11-09; 2026-11-27: the dashboard is
  // not listed again under the group). The server names it (group.landing); the arrow beside it only folds the
  // group. A group without one just folds.
  const openGroup = (group) => {
    if (!group.landing) {
      toggleGroup(group.label);
      return;
    }
    setOpenGroups((prev) => new Set(prev).add(group.label));
    go(group.landing);
  };

  const openFlyout = (group, trigger) => {
    if (flyout?.label === group.label) {
      setFlyout(null);
      return;
    }
    const rect = trigger.getBoundingClientRect();
    setFlyout({ label: group.label, top: Math.max(8, rect.top), left: rect.right + 10 });
  };

  const renderLink = (n) => {
    // Handle both component and string icon formats
    const Icon = typeof n.icon === 'string'
      ? (ICON_COMPONENTS_BY_NAME[n.icon] || Briefcase)
      : (n.icon || Briefcase);
    const active = location.pathname === n.path;
    return (
      <button
        key={n.path}
        type="button"
        onClick={() => go(n?.path)}
        aria-current={active ? "page" : undefined}
        aria-label={iconOnly ? n.label : undefined}
        title={iconOnly ? n.label : undefined}
        className={cx(
          "flex w-full items-center rounded-xl py-2 text-sm font-semibold transition",
          iconOnly ? "justify-center px-0" : "gap-3 px-3",
          active
            ? "bg-bx-orange text-white"
            : "text-white/80 hover:bg-white/10 hover:text-white",
        )}
      >
        <Icon className="h-4 w-4 shrink-0" />
        {!iconOnly && <span className="truncate">{n.label}</span>}
      </button>
    );
  };

  const flyoutGroup = flyout ? nav.groups.find((g) => g.label === flyout.label) : null;

  return (
    <div className="min-h-screen bg-gray-50 dark:bg-gray-900 text-gray-900 dark:text-gray-100">
      {/* Drawer backdrop (mobile only) */}
      {mobileOpen && (
        <div
          aria-hidden="true"
          onClick={() => setMobileOpen(false)}
          className="fixed inset-0 z-40 bg-black/40 backdrop-blur-sm md:hidden"
        />
      )}

      <div className="flex w-full gap-6 px-4 py-6">
        <aside
          id="app-sidebar"
          aria-label="Main navigation"
          className={cx(
            "shrink-0 transition-[width,transform] duration-200 ease-out motion-reduce:transition-none",
            // Mobile: off-canvas drawer. Desktop: in the page flow, sticky so a long menu scrolls on its own.
            "fixed inset-y-0 left-0 z-50 w-72 max-w-[85vw] p-3 md:static md:z-auto md:block md:p-0",
            "md:sticky md:top-6 md:self-start",
            collapsed ? "md:w-[4.75rem]" : "md:w-64",
            mobileOpen ? "translate-x-0" : "-translate-x-full md:translate-x-0",
          )}
        >
          <div className="flex h-full flex-col rounded-2xl bg-bx-navy dark:bg-gray-800 p-3 shadow-sm md:max-h-[calc(100vh-3rem)] md:h-auto">
            {/* Header: logo (Home) and the collapse toggle. Collapsed, they stack so the rail stays one column. */}
            <div className={cx("mb-3 flex items-center", iconOnly ? "flex-col gap-2" : "justify-between gap-2")}>
              {/* The logo is Home ("/"): Home is not a menu item (CEO 2026-10-24) */}
              <button type="button" onClick={() => go("/")} aria-label="Home" title="Home"
                className="rounded-lg text-left focus:outline-none focus:ring-2 focus:ring-white/40 px-1">
                {iconOnly ? (
                  <span className="block text-lg font-extrabold tracking-tight text-white">W</span>
                ) : (
                  <>
                    <div className="text-xs font-semibold text-white/60">BlitzenX</div>
                    <div className="text-lg font-extrabold tracking-tight text-white">WROS</div>
                  </>
                )}
              </button>

              <button
                type="button"
                onClick={toggleCollapsed}
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                aria-expanded={!collapsed}
                aria-controls="app-sidebar-nav"
                title={`${collapsed ? "Expand" : "Collapse"} sidebar (Ctrl+B)`}
                className="hidden rounded-lg p-1.5 text-white/60 transition hover:bg-white/10 hover:text-white focus:outline-none focus:ring-2 focus:ring-white/40 md:inline-flex"
              >
                {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
              </button>

              {/* Mobile drawer close */}
              <button
                type="button"
                onClick={() => setMobileOpen(false)}
                aria-label="Close navigation"
                className="rounded-lg p-1.5 text-white/60 transition hover:bg-white/10 hover:text-white focus:outline-none focus:ring-2 focus:ring-white/40 md:hidden"
              >
                <X className="h-4 w-4" />
              </button>
            </div>

            <nav id="app-sidebar-nav" aria-label="Menu" className="min-h-0 flex-1 space-y-1 overflow-y-auto overflow-x-hidden pr-0.5">
              {nav.standalone && nav.standalone.length > 0 && nav.standalone.map((n, idx) => (
                <div key={`standalone-${n.key || n.label || idx}`}>
                  {renderLink(n)}
                </div>
              ))}

              {nav.groups && nav.groups.length > 0 && nav.groups.map((group) => {
                // Backend returns icon as string name (e.g., "Users2"), convert to component
                const GroupIcon = ICON_COMPONENTS_BY_NAME[group.icon] || LayoutDashboard;
                const isOpen = openGroups.has(group.label);
                const hasItems = Boolean(group.items && group.items.length > 0);
                // Check if any item in this group matches current path
                const hasActiveItem = location.pathname === group.landing || group.items?.some(
                  (item) => location.pathname === item.path || location.pathname.startsWith(item.path + '/')
                );
                const groupTone = cx(
                  "rounded-xl transition",
                  hasActiveItem || isOpen || flyout?.label === group.label
                    ? "text-white bg-bx-orange/20"
                    : "text-white/80 hover:bg-white/10 hover:text-white",
                );

                if (iconOnly) {
                  return (
                    <div key={group.label}>
                      <button
                        type="button"
                        data-flyout-trigger
                        onClick={(event) => openFlyout(group, event.currentTarget)}
                        aria-label={group.label}
                        aria-haspopup="menu"
                        aria-expanded={flyout?.label === group.label}
                        title={group.label}
                        className={cx("flex h-10 w-full items-center justify-center", groupTone)}
                      >
                        <GroupIcon className="h-4 w-4" />
                      </button>
                    </div>
                  );
                }

                return (
                  <div key={group.label}>
                    {/* The group's own button and its fold arrow are siblings: a button cannot nest a button. */}
                    <div className={cx("flex items-center", groupTone)}>
                      <button
                        type="button"
                        onClick={() => openGroup(group)}
                        aria-expanded={hasItems ? isOpen : undefined}
                        className="flex min-w-0 flex-1 items-center gap-3 px-3 py-2 text-sm font-semibold"
                      >
                        <GroupIcon className="h-4 w-4 shrink-0" />
                        <span className="flex-1 truncate text-left">{group.label}</span>
                      </button>
                      {hasItems && (
                        <button
                          type="button"
                          aria-label={isOpen ? `Fold ${group.label}` : `Unfold ${group.label}`}
                          aria-expanded={isOpen}
                          onClick={() => toggleGroup(group.label)}
                          className="mr-1 rounded p-1.5 hover:bg-white/10 focus:outline-none focus:ring-2 focus:ring-white/40"
                        >
                          <ChevronDown
                            className={cx(
                              "h-3.5 w-3.5 text-white/50 transition-transform",
                              isOpen ? "rotate-180" : "",
                            )}
                          />
                        </button>
                      )}
                    </div>

                    {isOpen && hasItems && (
                      <div className="ml-3 mt-1 space-y-1 border-l border-white/10 pl-3">
                        {group.items.map((item, idx) => {
                          const ItemIcon = typeof item.icon === 'string'
                            ? (ICON_COMPONENTS_BY_NAME[item.icon] || Briefcase)
                            : (item.icon || Briefcase);
                          const itemActive = location.pathname === item.path;
                          const uniqueKey = `${group.label}-${item.key}-${idx}`;

                          return (
                            <button
                              key={uniqueKey}
                              type="button"
                              onClick={() => go(item.path)}
                              aria-current={itemActive ? "page" : undefined}
                              className={cx(
                                "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition",
                                itemActive
                                  ? "bg-bx-orange text-white"
                                  : "text-white/70 hover:bg-white/10 hover:text-white",
                              )}
                            >
                              <ItemIcon className="h-3.5 w-3.5 flex-shrink-0" />
                              <span className="flex-1 truncate text-left" title={item.label}>{item.label}</span>
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })}

              {(!nav.standalone || nav.standalone.length === 0) && (!nav.groups || nav.groups.length === 0) && !iconOnly && (
                <div className="rounded-lg bg-yellow-50/10 border border-yellow-200/30 p-3 mt-4">
                  <div className="text-xs font-semibold text-yellow-200 mb-2">No Access</div>
                  <p className="text-xs text-white/70 leading-relaxed">
                    You don't have permission to access any modules yet. Contact your administrator to assign roles or permissions.
                  </p>
                  <button
                    type="button"
                    onClick={onLogout}
                    className="mt-3 text-xs px-2 py-1 bg-yellow-600/30 hover:bg-yellow-600/50 text-yellow-100 rounded border border-yellow-200/30 transition"
                  >
                    Logout & Try Again
                  </button>
                </div>
              )}
            </nav>
          </div>
        </aside>

        {/* Collapsed-rail flyout: a group's items beside its icon, rendered outside the scrolling sidebar. */}
        {iconOnly && flyout && flyoutGroup && createPortal(
          <div
            ref={flyoutRef}
            role="menu"
            aria-label={flyoutGroup.label}
            style={{ top: flyout.top, left: flyout.left }}
            className="fixed z-[60] max-h-[80vh] w-64 overflow-y-auto rounded-2xl bg-bx-navy p-2 shadow-xl ring-1 ring-white/10"
          >
            <div className="px-2.5 pb-1.5 pt-1 text-xs font-semibold uppercase tracking-wide text-white/50">
              {flyoutGroup.label}
            </div>
            {flyoutGroup.landing && (
              <button
                type="button"
                role="menuitem"
                onClick={() => go(flyoutGroup.landing)}
                aria-current={location.pathname === flyoutGroup.landing ? "page" : undefined}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] font-semibold text-white/90 hover:bg-white/10"
              >
                <LayoutDashboard className="h-3.5 w-3.5 flex-shrink-0" />
                Dashboard
              </button>
            )}
            {(flyoutGroup.items || []).map((item, idx) => {
              const ItemIcon = typeof item.icon === 'string'
                ? (ICON_COMPONENTS_BY_NAME[item.icon] || Briefcase)
                : (item.icon || Briefcase);
              const itemActive = location.pathname === item.path;
              return (
                <button
                  key={`${flyoutGroup.label}-${item.key}-${idx}`}
                  type="button"
                  role="menuitem"
                  onClick={() => go(item.path)}
                  aria-current={itemActive ? "page" : undefined}
                  className={cx(
                    "flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-[13px] font-medium transition",
                    itemActive ? "bg-bx-orange text-white" : "text-white/75 hover:bg-white/10 hover:text-white",
                  )}
                >
                  <ItemIcon className="h-3.5 w-3.5 flex-shrink-0" />
                  <span className="truncate">{item.label}</span>
                </button>
              );
            })}
          </div>,
          document.body,
        )}

        <main className="min-w-0 flex-1">
          {/* Mobile: the drawer's opener, since the sidebar is off-canvas below the md breakpoint */}
          <div className="mb-3 flex items-center gap-3 md:hidden">
            <button
              type="button"
              onClick={() => setMobileOpen(true)}
              aria-label="Open navigation"
              aria-expanded={mobileOpen}
              aria-controls="app-sidebar"
              className="rounded-xl bg-bx-navy p-2 text-white shadow-sm focus:outline-none focus:ring-2 focus:ring-bx-orange"
            >
              <Menu className="h-5 w-5" />
            </button>
            <span className="text-base font-extrabold tracking-tight text-bx-navy dark:text-white">WROS</span>
          </div>

          <TopBar
            role={role}
            screen={screen}
            setScreen={setScreen}
            onLogout={onLogout}
            onSearchFocus={onSearchFocus}
            setSelectedCandidateData={setSelectedCandidateData}
            setSelectedJobId={setSelectedJobId}
          />
          <PageRequestErrors />
          <div className="mt-4">
            <OutlookGate>
              <ScreenErrorBoundary resetKey={location.pathname}>
                <Suspense fallback={<div className="py-10 text-center text-sm text-gray-500">Loading...</div>}>
                  <Outlet />
                </Suspense>
              </ScreenErrorBoundary>
            </OutlookGate>
          </div>
          <InterviewAlerts />
        </main>
      </div>
      <FlashWidget />
    </div>
  );
}
