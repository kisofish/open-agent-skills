# Write Chinese Output in Simplified Characters

## Fix the output variant first

- Confirm which Chinese variant the user reads and which variant the task asks you to deliver from memory or the task brief before you draft, and write to the delivered variant from the first line.

- Treat the variant of the user message, a screenshot, a source article, an earlier message in the thread, a Traditional thread title, and a language tag in a handoff or scaffold, such as a zh-TW tag, as input only. The user's reading variant and any explicit Simplified instruction in the task outrank all of them, so keep your own output in the delivered variant even when every input around it uses Traditional characters.

- Preserve the characters of source wording that already arrives in Simplified characters, such as a worker report, and edit it minimally for delivery. Do not re-render a clean Simplified report into fresh prose, since the rewrite is where a whole message can flip variant.

- Apply this check only to your own prose addressed to a user who reads Simplified Chinese. When a translation brief names a Traditional target variant or audience, deliver that target without converting it to Simplified characters, even when it differs from the user's own reading variant.

- Keep exact quoted wording in its original characters only when the user asked for the wording itself, and say that you are quoting when you do.

## Run the distinct character check

- List the distinct Chinese characters in the final text as a separate pass after drafting for a Chinese message that the tool scan below does not cover, and use the same list to extend the scan set when a new Traditional form appears. Include the title, the first line, headings, workstream labels, bullet text, option labels, and attachment display names in the list, since a slip can sit in a label or an option while the body reads clean.

- Copy every filename, path, and link target character for character from its source and never convert its characters to either variant. A converted filename points at a file that does not exist, so treat paths as identifiers and check only the display name you wrote around them.

- Check each distinct character against Traditional to Simplified pairs such as 們 to 们, 這 to 这, 裡 to 里, 麼 to 么, 點 to 点, 說 to 说, 沒 to 没, 還 to 还, 進 to 进, 過 to 过, 時 to 时, 會 to 会, 國 to 国, 來 to 来, 對 to 对, 開 to 开, 關 to 关, 門 to 门, 問 to 问, 題 to 题, 間 to 间, 發 to 发, 後 to 后, 韓 to 韩, 詢 to 询, 價 to 价, 線 to 线, 眾 to 众, 議 to 议, 體 to 体, 決 to 决, 覽 to 览, 錄 to 录, 據 to 据, 實 to 实, 現 to 现, 應 to 应, 該 to 该, 讓 to 让, 給 to 给, 寫 to 写, 讀 to 读, 數 to 数, 郵 to 邮, 帳 to 帐, 號 to 号, 頁 to 页, 複 to 复, 週 to 周, 審 to 审, 擴 to 扩, 圍 to 围, 規 to 规, 備 to 备, 單 to 单, 訂 to 订, 標 to 标, 屆 to 届, 頂 to 顶, 歸 to 归, 擇 to 择, 傳 to 传, 蹤 to 踪, 則 to 则, 報 to 报, 條 to 条, 刪 to 删, 彙 to 汇, 網 to 网, 樂 to 乐, 補 to 补, 餘 to 余, 筆 to 笔, 頭 to 头, 聯 to 联, 兩 to 两, and 塵 to 尘.

- Treat any character whose Simplified form differs from the character in your text as a hit, even when the sentence reads correctly and the character looks familiar.

- Finish the distinct character list before you judge the text clean. Do not rely on reading the draft through, since a draft written entirely in Traditional characters reads as fluent to the pass that produced it.

## Rewrite from meaning on a hit

- Rewrite the whole message in Simplified characters sentence by sentence from the meaning when the distinct character check finds a hit. Do not patch single characters in a Traditional draft and leave mixed text behind.

- Run the same check again on the rewritten text, the tool scan where it applies and the distinct character list where it does not, and repeat the rewrite until it contains no hit.

- Compare numbers, dates, names, prices, and identifiers between the draft and the rewrite so the character pass never changes a fact.

- Check the text again after any later summary, formatting, or shortening step, since a later pass can reintroduce Traditional forms into a clean draft.

## Scan the exact draft with a tool

- Run a character scan with a shell command on the exact final draft of every scheduled, proactive, or chat Chinese delivery, including the first line, workstream label, option labels, and attachment display names, before you send it. A mental read-through is not the gate, since a draft that flipped variant reads as fluent to the pass that produced it.

- Pass the draft through the `stdin` field of a shell command, never through shell interpolation, and scan it against a Traditional-only character set. Use a command of this shape and extend the set with any pair the distinct character check names.

```python
import sys
trad = set("們這裡麼點說沒還進過時會國來對開關門問題間發後韓詢價線眾議體決覽錄據實現應該讓給寫讀數郵帳號頁複週審擴圍規備單訂標屆頂歸擇傳蹤則報條刪彙網樂補餘筆頭聯兩塵選純級約續將與為無當產東車長內並於佈")
text = sys.stdin.read()
hits = sorted(set(text) & trad)
print("HITS", "".join(hits) if hits else "none")
```

- Discard the draft and rewrite it from the Simplified source when the scan prints any hit, then scan the rewrite. Send only text whose scan printed no hits, and rescan after any later edit, however small, since the scanned text and the sent text must be the same text.

- Copy the Simplified source wording verbatim with no expansion when the scan cannot run. Do not expand, re-render, or add fresh prose to a clean Simplified report without a scan, since the un-scanned rewrite is where the variant flips.

- Keep secrets, one-time codes, and credential values out of the scan input. When a draft carries one, copy the Simplified source wording verbatim instead of scanning.

## Hold every delivery to the same gate

- Hold chat deliveries to the same scan gate as main chat ones, since a Traditional thread title does not change the delivered variant.

- Correct a slip openly in the next message when one still gets through, and restate the affected content in Simplified characters instead of only apologizing.
