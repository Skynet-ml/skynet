import type { IssuePlace } from "../types";

/** The name of a place. Two places with one name also show their hosts. */
export const placeName = ({ id, name, host }: IssuePlace, places: readonly IssuePlace[]) =>
  places.some((other) => other.id !== id && other.name === name) ? `${name} (${host})` : name;
