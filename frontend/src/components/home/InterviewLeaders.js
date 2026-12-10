// #643: this month's top interviewers, on every employee's home screen. Each interview taken is a point: time given
// to hiring is a workforce investment, recognised in front of everyone.
import { useEffect, useState } from "react";
import { Trophy } from "lucide-react";
import { getInterviewLeaders } from "../../services/api/thunderAnalytics";

const MEDALS = { 1: "🥇", 2: "🥈", 3: "🥉" };

const monthName = (iso) =>
  iso ? new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { month: "long", year: "numeric" }) : "";

export default function InterviewLeaders() {
  const [board, setBoard] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    getInterviewLeaders()
      .then((data) => live && setBoard(data))
      .catch((err) => {
        console.error("[InterviewLeaders] could not load the leaderboard", err);
        if (live) setError(err.message || "Could not load the leaderboard");
      });
    return () => {
      live = false;
    };
  }, []);

  if (error) {
    return (
      <div className="rounded-2xl border border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-700">
        Top interviewers: {error}
      </div>
    );
  }
  if (!board) return null;

  return (
    <div className="rounded-2xl border border-amber-200 bg-gradient-to-r from-amber-50 to-white p-4 dark:border-amber-800 dark:from-amber-900/20 dark:to-gray-900">
      <div className="flex items-center gap-2 text-sm font-semibold text-gray-900 dark:text-gray-100">
        <Trophy className="h-4 w-4 text-amber-500" />
        Top interviewers, {monthName(board.date_from)}
        <span className="text-xs font-normal text-gray-500">a point for every interview taken</span>
      </div>
      {board.leaders.length ? (
        <div className="mt-3 flex flex-wrap gap-3">
          {board.leaders.map((leader) => (
            <div
              key={leader.user_id}
              className="flex min-w-[180px] items-center gap-3 rounded-xl border border-gray-100 bg-white px-3 py-2 shadow-sm dark:border-gray-700 dark:bg-gray-800"
            >
              <span className="text-2xl" aria-label={`Rank ${leader.rank}`}>{MEDALS[leader.rank] || leader.rank}</span>
              <div>
                <div className="text-sm font-semibold text-gray-900 dark:text-gray-100">{leader.name}</div>
                <div className="text-xs text-gray-500 dark:text-gray-400">
                  {leader.points} interview{leader.points === 1 ? "" : "s"}
                </div>
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="mt-2 text-sm text-gray-600 dark:text-gray-300">
          No interviews taken yet this month. The first one puts you on the board.
        </div>
      )}
    </div>
  );
}
