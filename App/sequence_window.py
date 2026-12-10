"""Tkinter window for sequential edits and captions."""
import os
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from App import APP_NAME
from App import quickcut_core as core
from App import sequence_core as seq

POSITIONS={'下':'bottom','中央':'center','上':'top'}
RESOLUTIONS={'横 720p':(1280,720),'横 1080p':(1920,1080),'縦 720p':(720,1280),'正方形 720p':(720,720)}

class SequenceWindow(tk.Toplevel):
    def __init__(self, app):
        super().__init__(app)
        self.app=app; self.ff=app.ffmpeg
        self.title(f'{APP_NAME}  ·  連結・キャプション'); self.minsize(630,550)
        self.loading = False
        self.infos=[]; self.caps=[]; self.runner=None; self.last=None; self.q=queue.Queue(); self.poll_id=None
        self.fps=tk.StringVar(value='30'); self.res=tk.StringVar(value='横 720p')
        self.quality=tk.StringVar(value='標準'); self.mute=tk.BooleanVar(value=False)
        self.pos=tk.StringVar(value='下'); self.size=tk.StringVar(value='36')
        self.start=tk.StringVar(value='0'); self.end=tk.StringVar(value='')
        self.total=tk.StringVar(); self.status=tk.StringVar(value='動画を追加してください。')
        root=ttk.Frame(self,padding=10); root.pack(fill='both',expand=True)
        ttk.Label(root,text='動画を上から順につなぎ、できあがる動画の時刻を基準に文字を入れます。').pack(anchor='w',pady=(0,6))
        clips=ttk.LabelFrame(root,text='1. 動画の順番',padding=6); clips.pack(fill='both',expand=True)
        self.clips=self.table(clips,('name','start','duration'),('動画','出力上の開始','長さ'),(350,110,110),4)
        row=ttk.Frame(clips); row.pack(fill='x',pady=(4,0))
        self.buttons(row,[('動画を追加…',self.add_files),('↑ 上へ',lambda:self.move(-1)),('↓ 下へ',lambda:self.move(1)),('削除',self.remove_clip)])
        ttk.Label(row,textvariable=self.total).pack(side='right')
        captions=ttk.LabelFrame(root,text='2. キャプション（不要なら空欄のまま）',padding=6); captions.pack(fill='both',expand=True,pady=5)
        self.captions=self.table(captions,('text','start','end','position'),('文字','開始','終了','位置'),(305,95,95,65),3)
        self.captions.bind('<<TreeviewSelect>>',self.load_cap)
        ed=ttk.Frame(captions); ed.pack(fill='x',pady=(5,0)); ed.columnconfigure(1,weight=1)
        ttk.Label(ed,text='文字').grid(row=0,column=0,sticky='nw',padx=(0,5))
        self.text=tk.Text(ed,height=2,width=28,wrap='char'); self.text.grid(row=0,column=1,sticky='ew')
        row=ttk.Frame(captions); row.pack(fill='x',pady=3)
        for label,var in [('開始',self.start),('終了',self.end)]:
            ttk.Label(row,text=label).pack(side='left',padx=(3,2)); ttk.Entry(row,textvariable=var,width=9).pack(side='left')
        ttk.Label(row,text='位置').pack(side='left',padx=(8,2)); ttk.Combobox(row,textvariable=self.pos,values=list(POSITIONS),width=5,state='readonly').pack(side='left')
        ttk.Label(row,text='文字サイズ').pack(side='left',padx=(8,2)); ttk.Spinbox(row,textvariable=self.size,from_=16,to=72,width=4).pack(side='left')
        ttk.Label(captions,text='時刻は「3.5」「1:05」など。終了を空欄にすると動画の最後まで表示。').pack(anchor='w')
        row=ttk.Frame(captions); row.pack(fill='x',pady=(4,0))
        self.buttons(row,[('文字を追加',self.add_cap),('選択行を更新',lambda:self.add_cap(True)),('文字を削除',self.remove_cap),('入力をクリア',self.clear_cap)])
        out=ttk.LabelFrame(root,text='3. MP4書き出し',padding=6); out.pack(fill='x')
        row=ttk.Frame(out); row.pack(fill='x')
        for name,var,values,width in [('サイズ',self.res,list(RESOLUTIONS),13),('FPS',self.fps,['15','24','25','30','60'],4),('画質',self.quality,['高画質','標準','小容量'],7)]:
            ttk.Label(row,text=name).pack(side='left',padx=(4,2)); ttk.Combobox(row,textvariable=var,values=values,state='readonly',width=width).pack(side='left')
        ttk.Checkbutton(row,text='無音',variable=self.mute).pack(side='left',padx=6)
        row=ttk.Frame(out); row.pack(fill='x',pady=(5,0))
        self.export_btn=ttk.Button(row,text='MP4を書き出し…',command=self.export); self.export_btn.pack(side='left')
        self.cancel_btn=ttk.Button(row,text='中止',command=self.cancel,state='disabled'); self.cancel_btn.pack(side='left',padx=3)
        self.open_btn=ttk.Button(row,text='結果を再生',command=self.open_result,state='disabled'); self.open_btn.pack(side='left')
        self.bar=ttk.Progressbar(row,maximum=100); self.bar.pack(side='left',fill='x',expand=True,padx=6)
        ttk.Label(out,textvariable=self.status,wraplength=600).pack(anchor='w',pady=(4,0))
        self.fps.trace_add('write',lambda *_:self.refresh_clips())
        self.refresh_clips(); self.protocol('WM_DELETE_WINDOW',self.close); self.poll_id=self.after(80,self.poll)

    def table(self,parent,cols,heads,widths,height):
        pane=ttk.Frame(parent); pane.pack(fill='both',expand=True)
        tree=ttk.Treeview(pane,columns=cols,show='headings',selectmode='browse',height=height)
        for c,h,w in zip(cols,heads,widths):
            tree.heading(c,text=h); tree.column(c,width=w,minwidth=56,stretch=c==cols[0])
        scroll=ttk.Scrollbar(pane,orient='vertical',command=tree.yview); tree.configure(yscrollcommand=scroll.set)
        tree.pack(side='left',fill='both',expand=True); scroll.pack(side='right',fill='y')
        return tree

    def buttons(self,row,items):
        for text,cmd in items: ttk.Button(row,text=text,command=cmd).pack(side='left',padx=(0,4))

    def add_info(self, info):
        self.infos.append(info)
        self.refresh_clips(len(self.infos) - 1)

    def add_files(self):
        if self.loading or self.runner:
            return
        paths = filedialog.askopenfilenames(parent=self, title="動画を追加（複数選択可）", filetypes=core.VIDEO_TYPES)
        if not paths:
            return
        if len(self.infos) + len(paths) > 30:
            return self.warn("動画は30本までです。")
        self.loading = True
        self.export_btn.configure(state="disabled")
        self.status.set("映像を読み込み中…")

        def load():
            errors = []
            for path in paths:
                try:
                    info, _ = core.open_media(self.ff, path, 128, 72)
                    self.q.put(("clip", info))
                except Exception as exc:
                    errors.append(str(exc))
            self.q.put(("loaded", errors))

        threading.Thread(target=load, daemon=True).start()

    def refresh_clips(self,select=None):
        self.clips.delete(*self.clips.get_children()); frames=0; fps=int(self.fps.get())
        for i,inf in enumerate(self.infos):
            n=max(1,round(inf.duration*fps))
            self.clips.insert('','end',iid=str(i),values=(Path(inf.path).name,f'{frames/fps:.3f} 秒',f'{n/fps:.3f} 秒'))
            frames+=n
        self.total.set(f'{len(self.infos)}本 / 計 {frames/fps:.3f}秒')
        if select is not None:
            self.clips.selection_set(str(select)); self.clips.see(str(select))

    def selected(self,table):
        a=table.selection(); return int(a[0]) if a else None

    def move(self,delta):
        i=self.selected(self.clips)
        if i is not None and 0<=i+delta<len(self.infos):
            self.infos[i],self.infos[i+delta]=self.infos[i+delta],self.infos[i]; self.refresh_clips(i+delta)

    def remove_clip(self):
        i=self.selected(self.clips)
        if i is not None: del self.infos[i]; self.refresh_clips()

    def refresh_caps(self):
        self.captions.delete(*self.captions.get_children())
        for i,c in enumerate(self.caps):
            label=next(k for k,v in POSITIONS.items() if v==c.position)
            self.captions.insert('','end',iid=str(i),values=(c.text.replace('\n',' / '),f'{c.start:g}',f'{c.end:g}' if c.end is not None else '最後まで',label))

    def load_cap(self,_event=None):
        i=self.selected(self.captions)
        if i is None: return
        c=self.caps[i]; self.text.delete('1.0','end'); self.text.insert('1.0',c.text)
        self.start.set(str(c.start)); self.end.set(str(c.end) if c.end is not None else '')
        self.pos.set(next(k for k,v in POSITIONS.items() if v==c.position)); self.size.set(str(c.size))

    def clear_cap(self):
        selected=self.captions.selection()
        if selected: self.captions.selection_remove(*selected)
        self.text.delete('1.0','end'); self.start.set('0'); self.end.set(''); self.pos.set('下'); self.size.set('36')

    def read_cap(self):
        text=self.text.get('1.0','end-1c').strip()
        try:
            return seq.Caption(text,seq.time_value(self.start.get() or '0'),seq.time_value(self.end.get()) if self.end.get().strip() else None,POSITIONS[self.pos.get()],int(self.size.get()))
        except ValueError as e:
            raise ValueError('開始・終了の時刻または文字サイズを確認してください。') from e

    def add_cap(self,replace=False):
        i=self.selected(self.captions) if replace else None
        if replace and i is None: return self.warn('更新するキャプションを選んでください。')
        try:
            c=self.read_cap(); caps=self.caps.copy()
            if i is None: caps.append(c)
            else: caps[i]=c
            seq.validate(self.infos,caps,*RESOLUTIONS[self.res.get()],int(self.fps.get()))
            self.caps=sorted(caps,key=lambda x:x.start); self.refresh_caps(); self.clear_cap()
        except ValueError as e: self.warn(str(e))

    def remove_cap(self):
        i=self.selected(self.captions)
        if i is not None: del self.caps[i]; self.refresh_caps(); self.clear_cap()

    def warn(self,s): messagebox.showwarning('連結・キャプション',s,parent=self)

    def export(self):
        if self.runner or self.loading: return
        try:
            caps=self.caps.copy(); infos=self.infos.copy(); w,h=RESOLUTIONS[self.res.get()]; fps=int(self.fps.get()); mute=self.mute.get()
            if self.text.get('1.0','end-1c').strip():
                draft=self.read_cap(); i=self.selected(self.captions)
                if i is None: caps.append(draft)
                else: caps[i]=draft
            seq.validate(infos,caps,w,h,fps)
            font=None
            if caps:
                try: from PIL import ImageFont
                except ImportError: raise ValueError('文字を入れるには Pillow が必要です。README の更新手順を確認してください。')
                font=core.find_font()
                if not font: raise ValueError('描画用のフォントが見つかりません。')
                ImageFont.truetype(font,24)
            crf={'高画質':19,'標準':23,'小容量':29}[self.quality.get()]
            source=Path(infos[0].path)
            dest=filedialog.asksaveasfilename(parent=self,initialdir=str(source.parent),initialfile=source.stem+'_edited.mp4',defaultextension='.mp4',filetypes=[('MP4','*.mp4')],confirmoverwrite=True)
            if not dest: return
            if Path(dest).suffix.lower()!='.mp4': raise ValueError('保存ファイル名の拡張子は .mp4 にしてください。')
            if seq.is_same_output(dest,[i.path for i in infos]): raise ValueError('元動画に上書きできません。別の名前を指定してください。')
        except (ValueError,OSError) as e: return self.warn(str(e))
        r=self.runner=core.Runner(); self.export_btn.configure(state='disabled'); self.cancel_btn.configure(state='normal')
        self.bar['value']=0; self.status.set('書き出し準備中…')
        def run():
            try:
                seq.export(self.ff,infos,caps,dest,w,h,fps,crf,mute,font,r,lambda *a:self.q.put(('progress',a)))
                self.q.put(('done',dest))
            except Exception as e: self.q.put(('error',str(e)))
        threading.Thread(target=run,daemon=True).start()

    def poll(self):
        try:
            while True:
                kind,data=self.q.get_nowait()
                if kind == 'clip':
                    self.add_info(data)
                    continue
                if kind == 'loaded':
                    self.loading = False
                    self.export_btn.configure(state='normal')
                    self.status.set(f"動画 {len(self.infos)} 本")
                    if data:
                        self.warn("\n\n".join(data))
                    continue
                if kind=='progress':
                    if self.runner and self.runner.cancelled: continue
                    i,n,r,label=data; self.bar['value']=max(0,(i+r)/n*100); self.status.set(f'{label} … {int(max(0,r)*100)}%'); continue
                self.runner=None; self.export_btn.configure(state='normal'); self.cancel_btn.configure(state='disabled')
                if kind=='done':
                    self.last=data; self.open_btn.configure(state='normal'); self.bar['value']=100
                    self.status.set(f'完了: {Path(data).name}')
                else:
                    self.bar['value']=0; self.status.set('中止しました' if '中止' in data else '書き出せませんでした')
                    if '中止' not in data: messagebox.showerror('連結・キャプション',data[-2400:],parent=self)
        except queue.Empty: pass
        self.poll_id=self.after(80,self.poll)

    def open_result(self):
        try: core.open_with_os(self.last)
        except OSError as e: self.warn(str(e))

    def cancel(self):
        if self.runner:
            self.runner.cancel(); self.status.set('中止処理中…'); self.cancel_btn.configure(state='disabled')

    def close(self):
        if self.runner: return self.warn('書き出し中です。閉じる場合は「中止」を押してください。')
        if self.poll_id: self.after_cancel(self.poll_id)
        self.app._sequence_win=None; self.destroy()
