// ===========================================================================
// market.js — which city stands for a market. The planet turns that city to the line when a page is
// about money or a product there. A currency or country that is not in the list has no city: the line
// then floats above the planet, which is what it does when there is nothing to touch.
// ===========================================================================
const CITY = {
  USD: "纽约", US: "纽约", 美国: "纽约", CAD: "多伦多", CA: "多伦多", 加拿大: "多伦多", MXN: "墨西哥城", MX: "墨西哥城", 墨西哥: "墨西哥城",
  BRL: "圣保罗", BR: "圣保罗", 巴西: "圣保罗", GBP: "伦敦", UK: "伦敦", GB: "伦敦", 英国: "伦敦", EUR: "柏林", DE: "柏林", 德国: "柏林",
  FR: "巴黎", 法国: "巴黎", IT: "罗马", 意大利: "罗马", ES: "马德里", 西班牙: "马德里", NL: "阿姆斯特丹", 荷兰: "阿姆斯特丹",
  PLN: "华沙", PL: "华沙", 波兰: "华沙", SEK: "斯德哥尔摩", SE: "斯德哥尔摩", 瑞典: "斯德哥尔摩", TRY: "伊斯坦布尔", 土耳其: "伊斯坦布尔",
  JPY: "东京", JP: "东京", 日本: "东京", CNY: "深圳", RMB: "深圳", CN: "深圳", 中国: "深圳", IDR: "雅加达", ID: "雅加达", 印尼: "雅加达",
  THB: "曼谷", TH: "曼谷", 泰国: "曼谷", VND: "胡志明市", VN: "胡志明市", 越南: "胡志明市", MYR: "吉隆坡", MY: "吉隆坡", 马来西亚: "吉隆坡",
  PHP: "马尼拉", PH: "马尼拉", 菲律宾: "马尼拉", SGD: "新加坡", SG: "新加坡", 新加坡: "新加坡", AUD: "悉尼", AU: "悉尼", 澳大利亚: "悉尼",
  AED: "迪拜", AE: "迪拜", 阿联酋: "迪拜", SAR: "利雅得", SA: "利雅得", 沙特: "利雅得", INR: "孟买", IN: "孟买", 印度: "孟买",
};
export const cityOf = (market) => CITY[String(market || "").trim().toUpperCase()] || CITY[String(market || "").trim()] || "";

// "US$860.50", "€2,460", "¥184,200": from a figure as it is written, for facts that hold no currency
// of their own. "¥" alone says yuan here, as everywhere in the app.
const SIGN = [[/US\$|\$/, "USD"], [/€|EUR/, "EUR"], [/£|GBP/, "GBP"], [/JP¥|JPY|日元/, "JPY"], [/¥|￥|CNY|元/, "CNY"],
  [/\b(USD|CAD|MXN|BRL|PLN|SEK|TRY|IDR|THB|VND|MYR|PHP|SGD|AUD|AED|SAR|INR)\b/, ""]];
export function cityOfFigure(text) {
  for (const [sign, currency] of SIGN) {
    const found = String(text || "").match(sign);
    if (found) return cityOf(currency || found[1]);
  }
  return "";
}
