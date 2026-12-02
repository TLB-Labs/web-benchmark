package main // PROTOTYPE, throwaway
import ("context";"crypto/sha256";"encoding/json";"net/http";"os";"strconv";"math/rand/v2"
"github.com/jackc/pgx/v5/pgxpool")
type item struct{ID int64 `json:"id"`;Org int `json:"org"`;Name string `json:"name"`;Cents int64 `json:"cents"`}
func main(){
 c,_:=pgxpool.ParseConfig(os.Getenv("DSN"));c.MaxConns=32
 p,err:=pgxpool.NewWithConfig(context.Background(),c);if err!=nil{panic(err)}
 work,_:=strconv.Atoi(os.Getenv("WORK"))
 http.HandleFunc("/plain",func(w http.ResponseWriter,r *http.Request){w.Write([]byte("ok"))})
 http.HandleFunc("/light",func(w http.ResponseWriter,r *http.Request){
  var i item;err:=p.QueryRow(r.Context(),"select id,org,name,cents from items where id=$1",rand.Int64N(200000)+1).Scan(&i.ID,&i.Org,&i.Name,&i.Cents)
  if err!=nil{http.Error(w,err.Error(),500);return};json.NewEncoder(w).Encode(i)})
 http.HandleFunc("/heavy",func(w http.ResponseWriter,r *http.Request){
  rows,err:=p.Query(r.Context(),"select id,org,name,cents from items where org=$1 order by id limit 25",rand.IntN(200)+1)
  if err!=nil{http.Error(w,err.Error(),500);return};defer rows.Close();out:=[]item{}
  for rows.Next(){var i item;rows.Scan(&i.ID,&i.Org,&i.Name,&i.Cents);out=append(out,i)}
  b:=make([]byte,1024);for k:=0;k<work;k++{h:=sha256.Sum256(b);copy(b,h[:])}
  json.NewEncoder(w).Encode(out)})
 http.ListenAndServe(os.Getenv("ADDR"),nil)
}
