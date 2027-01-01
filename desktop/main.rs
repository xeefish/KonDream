#![windows_subsystem = "windows"]
use std::{env, fs, io::{self, Read, Write}, net::{TcpListener,TcpStream,SocketAddr}, os::windows::{process::CommandExt,io::AsRawHandle}, path::PathBuf, process::{Command,Stdio},thread::sleep,time::{Duration,Instant}};
#[path = "ownership.rs"]
mod ownership;
type H = *mut std::ffi::c_void;
#[repr(C)]
#[derive(Default)]
struct FileTimeParts { low: u32, high: u32 }
#[repr(C)]
#[derive(Default)]
struct ByHandleFileInformation {
 dw_file_attributes: u32,
 creation_time: FileTimeParts,
 last_access_time: FileTimeParts,
 last_write_time: FileTimeParts,
 volume_serial_number: u32,
 file_size_high: u32,
 file_size_low: u32,
 number_of_links: u32,
 file_index_high: u32,
 file_index_low: u32,
}
#[repr(C)]
struct FileDispositionInfo { delete_file: u8 }
#[link(name="kernel32")]
extern "system" {
 fn CreateJobObjectW(a:H,n:*const u16)->H;
 fn SetInformationJobObject(h:H,kind:u32,p:H,n:u32)->i32;
 fn AssignProcessToJobObject(h:H,p:H)->i32;
 fn CloseHandle(h:H)->i32;
 fn CreateMutexW(a:H,b:i32,s:*const u16)->H;
 fn GetLastError()->u32;
 fn MoveFileW(from:*const u16,to:*const u16)->i32;
 fn GetFileInformationByHandle(file:H,info:*mut ByHandleFileInformation)->i32;
 fn SetFileInformationByHandle(file:H,kind:u32,info:*const std::ffi::c_void,size:u32)->i32;
}
#[link(name="user32")]
extern "system" {fn MessageBoxW(h:H,s:*const u16,t:*const u16,f:u32)->i32;}
const NIL:H=std::ptr::null_mut();
fn wide(s:&str)->Vec<u16>{s.encode_utf16().chain(Some(0)).collect()}
struct Handle(H);
impl Drop for Handle{fn drop(&mut self){unsafe{CloseHandle(self.0);}}}
fn job()->io::Result<Handle>{
 // Win64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION, kill only our service tree on exit.
 let j=Handle(unsafe{CreateJobObjectW(NIL,std::ptr::null())});
 let mut info=[0u64;18]; info[2]=0x2000;
 if j.0.is_null()||unsafe{SetInformationJobObject(j.0,9,info.as_mut_ptr().cast(),144)}==0{return Err(io::Error::last_os_error())}
 Ok(j)
}
fn http(addr:SocketAddr,path:&str,body:Option<&str>)->io::Result<Vec<u8>>{
 let mut s=TcpStream::connect_timeout(&addr,Duration::from_millis(350))?;
 s.set_read_timeout(Some(Duration::from_secs(20)))?;
 let method=if body.is_some(){"POST"}else{"GET"};
 let data=body.unwrap_or("");
 write!(s,"{method} {path} HTTP/1.1\r\nHost: {addr}\r\nConnection: close\r\nContent-Type: application/json\r\nX-Pet-Voice: stop\r\nContent-Length: {}\r\n\r\n{data}",data.len())?;
 let mut buf=Vec::new();s.read_to_end(&mut buf)?;
 if !buf.starts_with(b"HTTP/1.1 200"){return Err(io::Error::other(format!("请求失败 {path}")))}
 Ok(buf)
}
fn health(addr:SocketAddr)->io::Result<String>{
 let h=String::from_utf8_lossy(&http(addr,"/health",None)?).into_owned();
 if !h.contains("pet-voice-v1"){return Err(io::Error::other("本机端口被占用"))} Ok(h)
}
const WEIGHTS:&str="outputs/fubuki_rust_lora_3000_merged/Irodori-TTS-v5-Small";
fn ensure_safe_parent(root:&std::path::Path,path:&std::path::Path)->io::Result<()>{
 let parent=path.parent().ok_or_else(||io::Error::other("模型路径缺少父目录"))?;
 if !ownership::safe_directory_chain(root,parent){
  return Err(io::Error::other("模型路径包含重解析点或超出项目目录"));
 }
 Ok(())
}
fn open_checked_file(root:&std::path::Path,path:&std::path::Path)->io::Result<(fs::File,ownership::FileIdentity)>{
 use std::os::windows::fs::MetadataExt;
 ensure_safe_parent(root,path)?;
 let before=fs::symlink_metadata(path)?;
 if !before.file_type().is_file()||before.file_attributes()&FILE_ATTRIBUTE_REPARSE_POINT!=0{
  return Err(io::Error::other("模型输入不是普通文件"));
 }
 use std::os::windows::fs::OpenOptionsExt;
 let mut options=fs::OpenOptions::new();
 options.read(true).share_mode(FILE_SHARE_ALL).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
 let file=options.open(path)?;
 let identity=windows_identity_from_handle(&file)
  .ok_or_else(||io::Error::other("无法确认模型文件身份"))?;
 ensure_safe_parent(root,path)?;
 let after=fs::symlink_metadata(path)?;
 if !after.file_type().is_file()||after.file_attributes()&FILE_ATTRIBUTE_REPARSE_POINT!=0
   ||after.file_size()!=identity.size
   ||(after.last_write_time() as i128-WINDOWS_EPOCH_100NS)*100!=identity.mtime_ns
   ||windows_file_identity(root,path)!=Some(identity){
  return Err(io::Error::other("模型文件在打开期间发生变化"));
 }
 Ok((file,identity))
}
fn expand(root:&std::path::Path,dir:&std::path::Path)->io::Result<()> {
 use std::io::Seek;
 let (mut input,input_identity)=open_checked_file(root,&dir.join("compact.safetensors"))?;
 let (mut header_file,header_identity)=open_checked_file(root,&dir.join("header.bin"))?;
 if header_file.metadata()?.len()!=125080{return Err(io::Error::other("轻量模型文件损坏，请重新解压。"))}
 let mut header=vec![0u8;125080];
 ensure_safe_parent(root,&dir.join("header.bin"))?;
 header_file.read_exact(&mut header)?;
 let mut size=[0u8;8];
 ensure_safe_parent(root,&dir.join("compact.safetensors"))?;
 input.read_exact(&mut size)?;
 let start=u64::from_le_bytes(size).checked_add(8).ok_or_else(||io::Error::other("Invalid header"))?;
 const N:u64=4747741324/2;
 if header.len()!=125080 || input.metadata()?.len().checked_sub(start)!=Some(N+102414){
   return Err(io::Error::other("轻量模型文件损坏，请重新解压。"))
 }
 input.seek(std::io::SeekFrom::Start(start))?;
 let target=dir.join("model.safetensors");
 let tmp=dir.join("KonDream.partial");
 use std::os::windows::fs::OpenOptionsExt;
 let mut options=fs::OpenOptions::new();
 options.write(true).create_new(true).share_mode(FILE_SHARE_ALL)
  .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
 ensure_safe_parent(root,&tmp)?;
 let mut file=options.open(&tmp)?;
 let created_identity=windows_identity_from_handle(&file)
  .ok_or_else(||io::Error::other("无法确认临时模型文件身份"))?;
 let result=(|| -> io::Result<()> {
   file.write_all(&header)?;
   let mut src=vec![0u8;1024*1024];
   let mut dst=vec![0u8;src.len()*2];
   let mut left=N as usize;
   while left>0 {
     let n=left.min(src.len());
     input.read_exact(&mut src[..n])?;
     for (s,d) in src[..n].chunks_exact(2).zip(dst[..2*n].chunks_exact_mut(4)){
        d[2]=s[0];d[3]=s[1];
     }
     file.write_all(&dst[..2*n])?;
     left-=n;
   }
    // The final duration predictor bracket table is int8, not a float weight.
    io::copy(&mut input,&mut file)?;
     file.flush()?;
     ensure_safe_parent(root,&tmp)?;
     ensure_safe_parent(root,&target)?;
     if windows_identity_from_handle(&input)!=Some(input_identity)
       ||windows_identity_from_handle(&header_file)!=Some(header_identity)
       ||windows_identity_from_handle(&file)!=Some(created_identity)
       ||windows_file_identity(root,&tmp)!=Some(created_identity){
     return Err(io::Error::other("临时模型文件身份发生变化"));
    }
    match fs::symlink_metadata(&target){
     Ok(_)=>return Err(io::Error::new(io::ErrorKind::AlreadyExists,"目标模型文件已存在")),
     Err(err) if err.kind()!=io::ErrorKind::NotFound=>return Err(err),
     Err(_)=>{}
    }
    if unsafe{MoveFileW(wide(&tmp.to_string_lossy()).as_ptr(),wide(&target.to_string_lossy()).as_ptr())}==0{
     return Err(io::Error::last_os_error())
   }
    if !ownership::safe_directory_chain(root,dir)
      ||windows_identity_from_handle(&file)!=Some(created_identity)
      ||windows_file_identity(root,&target)!=Some(created_identity){
     return Err(io::Error::other("移动后的模型文件身份无法确认"));
    }
   Ok(())
  })();
  if let Some(identity)=windows_identity_from_handle(&file){
   let _=windows_remove_file_if_identity(root,&tmp,identity);
  }
  result
}
struct Cleanup { root:PathBuf, dir:PathBuf }
const FILE_ATTRIBUTE_REPARSE_POINT:u32=0x400;
const WINDOWS_EPOCH_100NS:i128=116_444_736_000_000_000;
const FILE_SHARE_ALL:u32=0x7;
const FILE_FLAG_OPEN_REPARSE_POINT:u32=0x0020_0000;
const DELETE_ACCESS:u32=0x0001_0000;
const FILE_READ_ATTRIBUTES:u32=0x80;
const FILE_DISPOSITION_INFO_CLASS:u32=4;
fn windows_identity_from_handle(file:&fs::File)->Option<ownership::FileIdentity>{
 let mut info=ByHandleFileInformation::default();
 if unsafe{GetFileInformationByHandle(file.as_raw_handle(),&mut info)}==0{return None}
 if info.dw_file_attributes&FILE_ATTRIBUTE_REPARSE_POINT!=0{return None}
 if info.volume_serial_number==0||(info.file_index_high==0&&info.file_index_low==0){return None}
 let ticks=((info.last_write_time.high as u64)<<32)|info.last_write_time.low as u64;
 Some(ownership::FileIdentity{
  device:info.volume_serial_number as u64,
  inode:((info.file_index_high as u64)<<32)|info.file_index_low as u64,
  size:((info.file_size_high as u64)<<32)|info.file_size_low as u64,
  mtime_ns:(ticks as i128-WINDOWS_EPOCH_100NS)*100,
 })
}
fn windows_file_identity(root:&std::path::Path,path:&std::path::Path)->Option<ownership::FileIdentity>{
 use std::os::windows::fs::MetadataExt;
 if !ownership::safe_directory_chain(root,path.parent()?){return None}
 let before=fs::symlink_metadata(path).ok()?;
 if !before.file_type().is_file()||before.file_attributes()&FILE_ATTRIBUTE_REPARSE_POINT!=0{return None}
 use std::os::windows::fs::OpenOptionsExt;
 let mut options=fs::OpenOptions::new();
 options.read(true).share_mode(FILE_SHARE_ALL).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
 let file=options.open(path).ok()?;
 let identity=windows_identity_from_handle(&file)?;
 if !ownership::safe_directory_chain(root,path.parent()?){return None}
 let after=fs::symlink_metadata(path).ok()?;
 if !after.file_type().is_file()||after.file_attributes()&FILE_ATTRIBUTE_REPARSE_POINT!=0
   ||after.file_size()!=identity.size
   ||(after.last_write_time() as i128-WINDOWS_EPOCH_100NS)*100!=identity.mtime_ns{return None}
 if !ownership::safe_directory_chain(root,path.parent()?) {return None}
 Some(identity)
}
fn windows_remove_file_if_identity(root:&std::path::Path,path:&std::path::Path,expected:ownership::FileIdentity)->bool{
 let Some(parent)=path.parent() else{return false};
 if !ownership::safe_directory_chain(root,parent){return false}
 use std::os::windows::fs::OpenOptionsExt;
 let mut options=fs::OpenOptions::new();
 options.access_mode(DELETE_ACCESS|FILE_READ_ATTRIBUTES)
   .share_mode(FILE_SHARE_ALL).custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
 let Ok(file)=options.open(path) else{return false};
 if windows_identity_from_handle(&file)!=Some(expected){return false}
 if !ownership::safe_directory_chain(root,parent){return false}
 let disposition=FileDispositionInfo{delete_file:1};
 unsafe{
  SetFileInformationByHandle(
   file.as_raw_handle(),FILE_DISPOSITION_INFO_CLASS,
   (&disposition as *const FileDispositionInfo).cast(),
   std::mem::size_of::<FileDispositionInfo>() as u32,
  )!=0
 }
}
impl Drop for Cleanup {fn drop(&mut self){
 if !ownership::safe_directory_chain(&self.root,&self.dir){return}
 if windows_file_identity(&self.root,&self.dir.join("compact.safetensors")).is_some() {
  let _=ownership::remove_if_owned(
   &self.root,&self.dir,"model.safetensors","model.safetensors.kondream-expanded","expanded",
   |path|windows_file_identity(&self.root,path),
   |path,identity|windows_remove_file_if_identity(&self.root,path,identity),
  );
  let _=ownership::remove_if_owned(
   &self.root,&self.dir,"KonDream.partial","KonDream.partial.kondream-managed","partial",
   |path|windows_file_identity(&self.root,path),
   |path,identity|windows_remove_file_if_identity(&self.root,path,identity),
  );
 }
}}
fn run()->io::Result<()>{
 let home=env::current_exe()?.parent().unwrap().to_path_buf();
 if !ownership::safe_directory_chain(&home,&home){
  return Err(io::Error::other("启动器目录包含重解析点或不可访问"));
 }
 let app=home.join("app");
 if env::args().any(|x|x=="--expand"){return expand(&home,&app.join(WEIGHTS))}
 let check=env::args().any(|x|x=="--check");
 let lock=Handle(unsafe{CreateMutexW(NIL,0,wide("Local\\KonDream.Portable.1").as_ptr())});
 if lock.0.is_null()||unsafe{GetLastError()}==183{return Err(io::Error::other("KonDream 已在运行，请切换至已有窗口。"))}
 let edge=["ProgramFiles(x86)","ProgramFiles","LOCALAPPDATA"].iter().filter_map(env::var_os).map(|p|PathBuf::from(p).join(r"Microsoft\Edge\Application\msedge.exe")).find(|x|x.is_file());
 if !check&&edge.is_none(){return Err(io::Error::other("未找到 Microsoft Edge。"))}
 let user=PathBuf::from(env::var_os("LOCALAPPDATA").ok_or_else(||io::Error::other("缺少本地用户目录"))?).join("KonDreamDesktop");
 fs::create_dir_all(&user)?;
 let log=fs::File::create(user.join("service.log"))?;
 let addr=TcpListener::bind("127.0.0.1:18876").or_else(|_|TcpListener::bind("127.0.0.1:0"))?.local_addr()?;
 let dir=app.join(WEIGHTS);
 if !ownership::safe_directory_chain(&home,&dir){
  return Err(io::Error::other("模型路径包含重解析点或超出项目目录"));
 }
 if dir.join("model.safetensors").exists() || dir.join("KonDream.partial").exists(){
   return Err(io::Error::other("检测到上次遗留的模型缓存，请先将缓存移出模型目录或重新解压。"))
 }
 let _cache=Cleanup{root:home.clone(),dir};
 let group=job()?;
 let mut server=Command::new(home.join("runtime/python.exe")).current_dir(&app)
   .args(["-E","-s","-B","-X","utf8","-u","-m","pet_voice.server","--chat","--port",&addr.port().to_string()])
   .env("KONDREAM_LAUNCHER",env::current_exe()?)
   .env("PET_VOICE_GPU_BACKUP_ROOT",&app).env_remove("IRODORI_MODELS").env_remove("IRO_CUDA_TF32")
   .creation_flags(0x08000000).stdin(Stdio::null()).stdout(log.try_clone()?).stderr(log).spawn()?;
 if unsafe{AssignProcessToJobObject(group.0,server.as_raw_handle())}==0{let err=io::Error::last_os_error();let _=server.kill();return Err(err)}
 let t=Instant::now();
 while health(addr).is_err(){
  if server.try_wait()?.is_some()||t.elapsed().as_secs()>35{return Err(io::Error::other("启动失败，请查看 %LOCALAPPDATA%\\KonDreamDesktop\\service.log"))}
  sleep(Duration::from_millis(200));
 }
 if check{
   let mut file=fs::File::create(home.join("check.txt"))?;
   for mode in ["rust","cpu"]{
    http(addr,&format!("/v1/wake?engine={mode}"),Some("{}"))?;
    let start=Instant::now();
    loop {
     let status=health(addr)?;
     if status.contains("\"status\":\"ready\""){writeln!(file,"{mode} ready")?;break}
     if status.contains("\"status\":\"error\"")||start.elapsed().as_secs()>180{return Err(io::Error::other(status))}
     sleep(Duration::from_millis(500));
    }
    let wav=http(addr,"/v1/speech",Some("{\"text\":\"あさくらつき、また会えたね！\",\"seed\":3000,\"steps\":16}"))?;
    let pos=wav.windows(4).position(|x|x==b"RIFF").ok_or_else(||io::Error::other("WAV missing"))?;
    if wav.len()-pos<10000{return Err(io::Error::other("WAV too short"))}
    writeln!(file,"{mode} WAV {} bytes",wav.len()-pos)?;
   }
 }else{
  fs::write(user.join("port.txt"),addr.port().to_string())?;
  let mut window=Command::new(edge.unwrap()).arg(format!("--app=http://{addr}/"))
    .arg(format!("--user-data-dir={}",user.join("Window").display()))
    .args(["--no-first-run","--no-default-browser-check","--disable-background-mode","--window-size=1100,820"]).spawn()?;
  while window.try_wait()?.is_none(){
    if server.try_wait()?.is_some(){return Err(io::Error::other("语音服务已退出。"))}
    sleep(Duration::from_millis(400));
  }
  let _=fs::remove_file(user.join("port.txt"));
 }
 let _=http(addr,"/local/shutdown",Some("{}"));
 for _ in 0..70{if server.try_wait()?.is_some(){break}sleep(Duration::from_millis(100))}
 Ok(())
}
fn main(){if let Err(err)=run(){
 if env::args().any(|x|x=="--expand"){eprintln!("{err}");std::process::exit(1)}
 if env::args().any(|x|x=="--check"){let _=fs::write(env::current_exe().unwrap().with_extension("error.txt"),err.to_string());}
 else{unsafe{MessageBoxW(NIL,wide(&err.to_string()).as_ptr(),wide("KonDream").as_ptr(),16);}}
 std::process::exit(1)
}}
