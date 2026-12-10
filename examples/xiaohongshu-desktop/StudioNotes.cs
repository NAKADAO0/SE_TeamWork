using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Windows.Forms;
using System.Xml.Serialization;
using System.Threading;

public class Note {
    public string Title, Body;
    public byte[] Photo;
    public bool Liked;
    public DateTime Created;
    public override string ToString() { return Title; }
}

public class NotesWindow : Form {
    readonly ListBox feed = new ListBox { Dock = DockStyle.Fill, IntegralHeight = false, AccessibleName = "笔记列表" };
    readonly TextBox title = new TextBox { Dock = DockStyle.Fill, MaxLength = 80, AccessibleName = "笔记标题" };
    readonly TextBox body = new TextBox { Dock = DockStyle.Fill, Multiline = true, ScrollBars = ScrollBars.Vertical, MaxLength = 5000, AccessibleName = "笔记正文" };
    readonly PictureBox photo = new PictureBox { Dock = DockStyle.Fill, SizeMode = PictureBoxSizeMode.Zoom };
    readonly Button like = new Button { AutoSize = true, Text = "点赞" };
    readonly Button publish = new Button { AutoSize = true, Text = "发布" };
    readonly Button attach = new Button { AutoSize = true, Text = "选择图片" };
    readonly Label status = new Label { Dock = DockStyle.Bottom, Height = 32, Padding = new Padding(12,5,0,0) };
    readonly string file;
    readonly XmlSerializer serializer = new XmlSerializer(typeof(List<Note>));
    List<Note> notes;
    byte[] draftImage;
    public NotesWindow(string dir) {
        Directory.CreateDirectory(dir); file = Path.Combine(dir,"notes.xml");
        if (File.Exists(file)) using (var stream=File.OpenRead(file)) notes=(List<Note>)serializer.Deserialize(stream);
        else notes=new List<Note>();
        Text="笔记集 · 小红书风格桌面版"; Font=new Font("Microsoft YaHei UI",10); Size=new Size(880,620); MinimumSize=new Size(650,450); StartPosition=FormStartPosition.CenterScreen;
        var left=new Panel { Dock=DockStyle.Left, Width=225, Padding=new Padding(12) };
        var newNote=new Button { Text="写笔记", Dock=DockStyle.Bottom, Height=42 };
        left.Controls.Add(feed); left.Controls.Add(newNote);
        var right=new TableLayoutPanel { Dock=DockStyle.Fill, Padding=new Padding(16), ColumnCount=1, RowCount=7 };
        foreach(var h in new[]{24,34,24}) right.RowStyles.Add(new RowStyle(SizeType.Absolute,h));
        right.RowStyles.Add(new RowStyle(SizeType.Percent,42)); right.RowStyles.Add(new RowStyle(SizeType.Percent,58)); right.RowStyles.Add(new RowStyle(SizeType.Absolute,42));
        right.Controls.Add(new Label {Text="标题"},0,0); right.Controls.Add(title,0,1); right.Controls.Add(new Label {Text="正文"},0,2); right.Controls.Add(body,0,3); right.Controls.Add(photo,0,4);
        var actions=new FlowLayoutPanel { Dock=DockStyle.Fill }; actions.Controls.AddRange(new Control[]{attach,publish,like});right.Controls.Add(actions,0,5);
        Controls.Add(right);Controls.Add(left);Controls.Add(status);
        newNote.Click+=(s,e)=>{feed.ClearSelected(); Edit(null);title.Focus();};
        feed.SelectedIndexChanged+=(s,e)=>Edit(feed.SelectedItem as Note);
        publish.Click+=(s,e)=>Guard(Publish);like.Click+=(s,e)=>Guard(Toggle);
        attach.Click+=(s,e)=>Guard(ChooseImage);
        foreach(var note in notes)feed.Items.Add(note);
        if(notes.Count>0)feed.SelectedIndex=0;else Edit(null);
    }
    void Guard(Action action) { try {action();}catch(Exception ex){status.Text=ex.Message;} }
    void Edit(Note n) {
        title.ReadOnly=body.ReadOnly=n!=null;title.Text=n==null?"":n.Title;body.Text=n==null?"":n.Body;
        publish.Visible=attach.Visible=n==null;like.Visible=n!=null;like.Text=n!=null&&n.Liked?"取消点赞 · 1":"点赞 · 0";
        draftImage=null;ShowPhoto(n==null?null:n.Photo);status.Text=n==null?"写下你的笔记，可附一张图片。":n.Created.ToLocalTime().ToString("yyyy-MM-dd HH:mm");
    }
    void ShowPhoto(byte[] bytes) {
        Image next=null;
        if(bytes!=null)using(var ms=new MemoryStream(bytes))using(var img=Image.FromStream(ms))next=new Bitmap(img);
        var old=photo.Image;photo.Image=next;if(old!=null)old.Dispose();
    }
    void ChooseImage() {
        using(var dialog=new OpenFileDialog{Filter="图片|*.jpg;*.jpeg;*.png;*.bmp"}) {
            if(dialog.ShowDialog(this)!=DialogResult.OK)return;
            if(new FileInfo(dialog.FileName).Length>8*1024*1024)throw new IOException("请选择 8 MB 以内的图片。");
            var bytes=File.ReadAllBytes(dialog.FileName);ShowPhoto(bytes);draftImage=bytes;
        }
    }
    void Save() {
        var temp=file+".tmp";using(var fs=File.Create(temp)){serializer.Serialize(fs,notes);fs.Flush(true);}
        if(File.Exists(file))File.Replace(temp,file,null);else File.Move(temp,file);
    }
    void Publish() {
        if(string.IsNullOrWhiteSpace(title.Text)||string.IsNullOrWhiteSpace(body.Text)){status.Text="请填写标题和正文。";return;}
        var n=new Note{Title=title.Text.Trim(),Body=body.Text.Trim(),Created=DateTime.UtcNow,Photo=draftImage};notes.Insert(0,n);
        try{Save();}catch{notes.RemoveAt(0);throw;}feed.Items.Insert(0,n);feed.SelectedIndex=0;
    }
    void Toggle() {var n=feed.SelectedItem as Note;if(n==null)return;n.Liked=!n.Liked;try{Save();}catch{n.Liked=!n.Liked;throw;}Edit(n);}
}
public static class Program {
    [STAThread] public static void Main() {
        Application.EnableVisualStyles();Application.SetCompatibleTextRenderingDefault(false);
        var dir=Environment.GetEnvironmentVariable("STUDIO_NOTES_DATA")??Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"StudioNotesDesktop");
        using(var mutex=new Mutex(false,@"Local\StudioNotesDesktop-"+Path.GetFullPath(dir).ToUpperInvariant().GetHashCode())){
            if(!mutex.WaitOne(0)){MessageBox.Show("笔记集已打开。");return;}
            try{Application.Run(new NotesWindow(dir));}catch(Exception e){MessageBox.Show(e.Message,"打开笔记集失败");}finally{mutex.ReleaseMutex();}
        }
    }
}
