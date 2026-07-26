import "./app.css";
import App from "./App.svelte";

const target = document.getElementById("root");
if (!target) throw new Error("Missing #root element");
new App({ target });
