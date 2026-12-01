"""Scratch only, build infrastructure only: lets the 0.6.3 tag's setup script run where the runtime library archive it
downloads is no longer served. The library is loaded at run time by features the recorder example never uses; a
placeholder file stands in for it. No product code is touched. Usage: v063_setup_patch.py <repo root>"""
import sys

p = sys.argv[1] + "/scripts/setup.js"
s = open(p).read()
old = "async function setupWindowsOnnxRuntime() {\n"
if s.count(old) == 1 and "onnxruntime-win-x64-1.24.2.zip" in s:
    s = s.replace(
        old,
        old
        + """	if (process.env.FUZZ_SKIP_ONNX === "1") {
		const dir = path.join(targetDir, "native-deps", "onnxruntime", "lib");
		await fs.mkdir(dir, { recursive: true });
		const placeholder = path.join(dir, "onnxruntime.dll");
		await fs.writeFile(placeholder, "");
		return placeholder;
	}
""",
    )
    open(p, "w").write(s)
    print("setup patch applied")
else:
    print("setup patch not needed in this tree")
