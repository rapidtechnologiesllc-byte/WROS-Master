// #728 -- Daily management dashboard API wrapper (the Daily tab of the Recruitment Dashboard).
import { apiRequest } from "./client";

export const getDailyDashboard = async (day) => {
  const params = day ? `?day=${day}` : "";
  const { data } = await apiRequest(`/recruitment/daily-dashboard${params}`, { method: "GET" });
  return data;
};
