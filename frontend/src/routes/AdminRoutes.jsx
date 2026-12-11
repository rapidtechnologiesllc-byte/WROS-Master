import lazyScreen from "../utils/lazyScreen";
import { Route } from "react-router-dom";
import { Navigate } from "react-router-dom";

// Screens load when first opened (one chunk each), not all in the bundle every page downloads
const SystemScreen = lazyScreen(() => import("../screens/SystemScreen"));
const WorkforceScreen = lazyScreen(() => import("../screens/WorkforceScreen"));
const WorkforceSegmentScreen = lazyScreen(() => import("../screens/WorkforceSegmentScreen"));
const BenchScreen = lazyScreen(() => import("../screens/BenchScreen"));
const CoreCertificationScreen = lazyScreen(() => import("../screens/CoreCertificationScreen"));
const AssetLedgerScreen = lazyScreen(() => import("../screens/AssetLedgerScreen"));

export const adminRoutes = [
  // System: health, error logs, agent health, message queue, SLM learning and AI config, a tab each (old routes redirect)
  <Route key="admin-system" path="admin/system" element={<SystemScreen />} />,
  // Asset Ledger (IT Admin): every device, its courier movements, defects and leavers' clearance
  <Route key="admin-assets" path="admin/assets" element={<AssetLedgerScreen />} />,
  <Route key="admin-messagequeue" path="admin/messagequeue" element={<Navigate to="/admin/system?view=queue" replace />} />,
  <Route key="admin-slm" path="admin/slm" element={<Navigate to="/admin/system?view=dashboard" replace />} />,
  <Route key="admin-slm-training" path="admin/slm-training" element={<Navigate to="/admin/system?view=training" replace />} />,
  <Route key="admin-slm-dashboard" path="admin/slm-dashboard" element={<Navigate to="/admin/system?view=dashboard" replace />} />,
  <Route key="admin-slm-learning-transcript" path="admin/slm-learning-transcript" element={<Navigate to="/admin/system?view=transcript" replace />} />,
  // Workforce Overview (bench / Staff Aug / Direct) + Utilization & Bench Cost, a tab each
  <Route key="workforce" path="workforce" element={<WorkforceScreen />} />,
  <Route key="workforce-flag" path="workforce/flags/:flagSlug" element={<WorkforceSegmentScreen />} />,
  <Route key="workforce-core-cert" path="workforce/core-certification" element={<CoreCertificationScreen />} />,
  <Route key="workforce-bench" path="workforce/bench" element={<BenchScreen />} />,
  <Route key="workforce-group" path="workforce/:groupSlug" element={<WorkforceSegmentScreen />} />
];
