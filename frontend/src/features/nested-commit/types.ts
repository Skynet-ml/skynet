/** One repository in the folder of the chat. */
export interface RepositoryChoice {
  /** Path from the folder of the chat. The main repository has an empty path. */
  path: string;
  /** The name of its folder. */
  name: string;
  /** A submodule: the main repository records which commit of it to use. */
  submodule: boolean;
  /** How many files changed. */
  changed: number;
  /** Commits that are not on the remote. */
  ahead: number;
  /** It has a commit or a push to do. */
  open: boolean;
}
