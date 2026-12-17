import React from "react";

// Each resume a candidate has, dated, newest first, with what changed from the one before (#resume versions).
// Nothing is shown when there is only the one resume.
const ResumeVersions = ({ versions }) => {
  if (!Array.isArray(versions) || versions.length === 0) return null;
  return (
    <div className="mt-4 border-t pt-3" data-testid="resume-versions">
      <h4 className="text-xs font-semibold text-gray-700 mb-2">Resume versions ({versions.length})</h4>
      <ul className="space-y-3">
        {versions.map((version) => {
          const compare = version.compared_with_previous;
          const dated = version.uploaded_at ? new Date(version.uploaded_at).toLocaleString() : "date unknown";
          return (
            <li key={version.version_id} className="text-xs text-gray-700">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-gray-900">{dated}</span>
                <span className="text-gray-500">{version.file_name}</span>
                {version.latest && <span className="px-1.5 py-0.5 rounded bg-blue-100 text-blue-800">Latest</span>}
                {version.first && <span className="px-1.5 py-0.5 rounded bg-gray-100 text-gray-700">First resume</span>}
                {compare?.same_resume && (
                  <span className="px-1.5 py-0.5 rounded bg-green-100 text-green-800">Same resume as the one before</span>
                )}
              </div>
              {compare && !compare.same_resume && (
                <ul className="mt-1 ml-4 list-disc text-gray-600">
                  {compare.changes.map((change) => (
                    <li key={change}>{change}</li>
                  ))}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
};

export default ResumeVersions;
