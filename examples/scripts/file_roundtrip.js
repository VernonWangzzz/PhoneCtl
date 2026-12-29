// 设备文件读写（Agent 根目录 getExternalFilesDir()/phonectl，≤16MB）
filePush("examples/hello.txt", "aGVsbG8gcGhvbmUtY3Rs"); // base64("hello phone-ctl")
var got = filePull("examples/hello.txt");
console.log("fileList=" + JSON.stringify(fileList("examples")));
fileDelete("examples/hello.txt");
got;
