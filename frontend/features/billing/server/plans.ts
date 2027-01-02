import { request } from "../../auth/server/backend";
import type { Plan } from "../types";

/** The plans for sale, cheapest first, or null if they can't be loaded. Needs no session. */
export async function getPlans(): Promise<Plan[] | null> {
  try {
    return await (await request("/api/plans")).json();
  } catch (error) {
    console.error("billing: could not load the plans", error);
    return null;
  }
}
