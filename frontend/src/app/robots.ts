import type { MetadataRoute } from "next";
import { getSiteUrl } from "@/shared/lib/site-config";

const siteUrl = getSiteUrl();

export default function robots(): MetadataRoute.Robots {
  return {
    rules: {
      userAgent: "*",
      // A crawler that runs the page scripts needs the message catalog, which is under /login.
      allow: ["/", "/login/messages/"],
      disallow: ["/api/", "/login", "/docs-search", "/docs-md/"],
    },
    sitemap: `${siteUrl}/sitemap.xml`,
  };
}
