import { apiRequest } from "./client";

// Top bar global search: candidates, jobs and employees the signed-in user may see.
export const searchEverything = async (query) => {
  const { data } = await apiRequest(`/search?q=${encodeURIComponent(query)}`, { method: "GET" });
  return data;
};
