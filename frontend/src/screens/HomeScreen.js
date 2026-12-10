// The employee home (#643, CEO 2026-12-10): opened by the Home button in the top bar, and where an employee without a
// role dashboard lands. The role dashboards (CEO, CFO, Partner, BU Head) stay behind the logo, unchanged.
// The company feed (posts, praise, celebrations, more leaderboards: #644) grows here.
import InterviewLeaders from "../components/home/InterviewLeaders";

export default function HomeScreen() {
  return (
    <div className="mx-auto max-w-4xl space-y-4">
      <h1 className="text-xl font-semibold text-gray-900 dark:text-gray-100">Home</h1>
      <InterviewLeaders />
    </div>
  );
}
