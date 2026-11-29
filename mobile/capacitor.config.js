// The app is a native shell around the live site, so it needs the site's address when you build it:
//   APP_URL=https://your-app.onrender.com npx cap sync android
const url = process.env.APP_URL;
if (!url) throw new Error("Set APP_URL to your Extra Hand address, for example https://extrahand.onrender.com");

module.exports = {
  appId: "com.extrahand.app",
  appName: "Extra Hand",
  webDir: "www",
  server: { url, androidScheme: "https", errorPath: "offline.html", allowNavigation: [new URL(url).host] },
  plugins: { PushNotifications: { presentationOptions: ["badge", "sound", "alert"] } },
};
