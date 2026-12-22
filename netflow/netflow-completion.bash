# Completar com TAB - NetFlow Manager (instalado em /etc/bash_completion.d/netflow)
_netflow_complete() {
    local cur="${COMP_WORDS[COMP_CWORD]}"
    local IFS=$'\n'
    local out
    out=$(/usr/bin/python3 /opt/netflow/scripts/complete.py "${COLUMNS:-80}" "${COMP_WORDS[0]}" "$COMP_CWORD" "${COMP_WORDS[@]:1}" 2>/dev/null)
    if [ "$out" = "__FILES__" ]; then
        compopt -o filenames 2>/dev/null
        COMPREPLY=( $(compgen -f -- "$cur") )
    else
        compopt -o nosort 2>/dev/null   # mantém a ordem do menu
        COMPREPLY=( $out )
    fi
}
complete -F _netflow_complete netflow-hosts netflow-query netflow-backup netflow-retention netflow-sync show cgnat
# lista as opções já no primeiro TAB (em vez de exigir dois)
[[ $- == *i* ]] && bind 'set show-all-if-ambiguous on' 2>/dev/null
