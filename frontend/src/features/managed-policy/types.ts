/** Why an organization locked a setting. The locked value itself comes with the setting. */
export interface ManagedPolicy {
  organization: string;
  /** The organization's own words. */
  reason?: string;
  supportUrl?: string;
}
