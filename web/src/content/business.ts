/** The business profile, read from the same app/business.json the API uses. */
import data from "../../../app/business.json";

export interface Business {
  name: string;
  description: string;
  timezone: string;
  contact: { whatsapp: string; email: string; office_hours: string };
  starter_questions: string[];
  privacy_notice: string;
}

export const business: Business = data;

/** "+977 9800000000" → "https://wa.me/9779800000000" */
export function whatsappLink(number: string): string {
  return `https://wa.me/${number.replace(/\D/g, "")}`;
}
