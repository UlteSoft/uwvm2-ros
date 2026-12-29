set -e
base=$P/abb/upstream
export LD_LIBRARY_PATH=$N/tools/usr/lib/x86_64-linux-gnu
mkdir -p cpp/abb
for m in abb_libegm abb_librws abb_egm_rws_managers;do
 echo "#define ${m^^}_EXPORT" > cpp/abb/${m}_export.h
 echo "#define ${m^^}_DEPRECATED [[deprecated]]" >> cpp/abb/${m}_export.h
 if test -d "$base/$m/proto";then tools/usr/bin/protoc -I "$base/$m/proto" -I "$base/abb_libegm/proto" --cpp_out=cpp/abb "$base/$m/proto/"*.proto;fi
done
